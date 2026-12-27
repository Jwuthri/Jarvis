"""XaiRealtimeBackend over an in-memory transport, and XaiRealtimeTransport over a fake ``websockets`` module.

No provider is contacted: server events are synthetic, written from the xAI documentation of
2026-12-19, and the real ``websockets`` package is never imported.
"""

import asyncio
import base64
import json
import sys
import types
import unittest
from typing import Any
from unittest import mock

from jarvis.live import openai_codec as oc
from jarvis.live import openai_realtime as ort
from jarvis.live import xai_codec as xc
from jarvis.live import xai_realtime as xr
from jarvis.live.base import (
    AudioOut,
    BackendClosedError,
    Closed,
    Error,
    Idle,
    LiveBackend,
    Ready,
    ResponseDone,
    SessionConfig,
    ToolCall,
    ToolResultRemoved,
    Transcript,
)

from tests.unit.test_xai_codec import CFG, load_synthetic

_DROP = object()


class FakeTransport:
    """In-memory xAI connection: session.created and conversation.created on open, session.updated on update."""

    def __init__(self, session_id: str, *, refuse_update: bool = False) -> None:
        self.session_id = session_id
        self.refuse_update = refuse_update
        self.sent: list[dict[str, Any]] = []
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()
        self.closed = False
        self.push(
            {"type": "session.created", "session": {"id": session_id, "type": "realtime", "object": "realtime.session"}},
            {"type": "conversation.created", "conversation": {"id": f"conv_{session_id}", "object": "realtime.conversation"}},
        )

    def push(self, *events: dict[str, Any]) -> None:
        for event in events:
            self.inbox.put_nowait(event)

    def drop(self) -> None:
        self.inbox.put_nowait(_DROP)

    async def send(self, event: dict[str, Any]) -> None:
        if self.closed:
            raise ort.TransportClosed("closed")
        self.sent.append(event)
        if event["type"] == "session.update":
            if self.refuse_update:
                self.push({"type": "error", "error": {"type": "invalid_request_error", "code": "invalid_value", "message": "bad tools"}})
            else:
                self.push({"type": "session.updated", "session": {"id": self.session_id}})

    async def recv(self) -> dict[str, Any]:
        event = await self.inbox.get()
        if event is _DROP:
            self.closed = True
            raise ort.TransportClosed("connection dropped")
        return event

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.inbox.put_nowait(_DROP)

    def after_handshake(self) -> list[dict[str, Any]]:
        return [e for e in self.sent if e["type"] != "session.update"]


class FakeProvider:
    def __init__(self, *, refuse_update: bool = False) -> None:
        self.refuse_update = refuse_update
        self.transports: list[FakeTransport] = []
        self.models: list[str] = []

    async def __call__(self, model: str) -> FakeTransport:
        self.models.append(model)
        transport = FakeTransport(f"sess_{len(self.transports)}", refuse_update=self.refuse_update)
        self.transports.append(transport)
        return transport

    @property
    def last(self) -> FakeTransport:
        return self.transports[-1]


def created(response_id: str) -> dict[str, Any]:
    return {"type": "response.created", "response": {"id": response_id, "object": "realtime.response", "status": "in_progress", "output": []}}


def done(response_id: str, status: str = "completed", output: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"id": response_id, "object": "realtime.response", "status": status, "metadata": None}
    if output is not None:
        body["output"] = output
    return {"type": "response.done", "response": body}


def audio_delta(response_id: str, item_id: str, nbytes: int) -> dict[str, Any]:
    return {
        "type": "response.output_audio.delta",
        "response_id": response_id,
        "item_id": item_id,
        "output_index": 0,
        "content_index": 0,
        "delta": base64.b64encode(bytes(nbytes)).decode(),
    }


def assistant_item(response_id: str, item_id: str) -> dict[str, Any]:
    return {
        "type": "response.output_item.added",
        "response_id": response_id,
        "output_index": 0,
        "item": {"id": item_id, "object": "realtime.item", "type": "message", "status": "in_progress", "role": "assistant", "content": []},
    }


def transcript_delta(response_id: str, item_id: str, text: str) -> dict[str, Any]:
    return {"type": "response.output_audio_transcript.delta", "response_id": response_id, "item_id": item_id, "delta": text}


class BackendTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.provider = FakeProvider()
        self.backend = xr.XaiRealtimeBackend(
            self.provider, retry_delays_s=(0.0, 0.0), notify_silence_s=0.05, vad_response_wait_s=0.1
        )
        self.received: list[Any] = []
        await self.backend.connect(CFG)
        self.consumer = asyncio.create_task(self._consume())
        await self.wait_for(lambda: bool(self.of(Ready)))

    async def asyncTearDown(self) -> None:
        await self.backend.close()
        await asyncio.wait_for(self.consumer, 1)

    async def _consume(self) -> None:
        async for event in self.backend.events():
            self.received.append(event)

    async def wait_for(self, predicate, timeout: float = 1.0) -> None:
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.002)

    def of(self, kind: type) -> list[Any]:
        return [e for e in self.received if isinstance(e, kind)]

    async def tool_call(self, call_id: str = "call_1") -> None:
        """Response r1 makes call ``call_id`` (item fc_<call_id>) and ends without audio."""
        events = load_synthetic("tool_call")
        text = json.dumps(events).replace("resp_x2", "r1").replace("fc_x1", f"fc_{call_id}").replace("call_x1", call_id)
        self.provider.last.push(*json.loads(text))
        await self.wait_for(lambda: bool(self.of(ToolCall)) and bool(self.of(Idle)))


class ConnectTest(BackendTestCase):
    async def test_connect_configures_session_and_emits_ready(self) -> None:
        transport = self.provider.last
        self.assertEqual(self.provider.models, ["grok-voice-3.0"])
        self.assertEqual(transport.sent, [xc.session_update(CFG)])
        self.assertEqual(self.received[0], Ready("sess_0", recv_t_us=self.received[0].recv_t_us))
        self.assertIsInstance(self.backend, LiveBackend)
        self.assertEqual(dict(self.backend.decoder.unknown_types), {})  # conversation.created is known

    async def test_capabilities(self) -> None:
        caps = self.backend.caps
        self.assertEqual((caps.audio_in_rate, caps.audio_out_rate, caps.video, caps.max_fps), (24000, 24000, "none", 0.0))
        self.assertEqual((caps.async_tools, caps.resumption, caps.max_connection_s, caps.tested), (False, False, 7200, False))

    async def test_full_turn_from_synthetic_events(self) -> None:
        events = load_synthetic("plain_turn")
        start = next(i for i, e in enumerate(events) if e["type"] == "session.updated") + 1
        self.provider.last.push(*events[start:])
        await self.wait_for(lambda: bool(self.of(Idle)))
        self.assertEqual(self.of(ResponseDone)[0].total_samples, sum(len(a.pcm) // 2 for a in self.of(AudioOut)))

    async def test_send_audio_and_close(self) -> None:
        await self.backend.send_audio(b"\x00\x01" * 480)
        self.assertEqual(self.provider.last.after_handshake(), [oc.audio_append(b"\x00\x01" * 480)])
        await self.backend.close()
        await asyncio.wait_for(self.consumer, 1)
        self.assertIsInstance(self.received[-1], Closed)
        with self.assertRaises(BackendClosedError):
            await self.backend.send_audio(b"\x00\x00")


class ConnectRefusalTest(unittest.IsolatedAsyncioTestCase):
    async def test_resume_token_is_refused_before_anything_opens(self) -> None:
        provider = FakeProvider()
        backend = xr.XaiRealtimeBackend(provider)
        cfg = SessionConfig(model="grok-voice-3.0", instructions="x", voice="eve", language="en", resume_token="conv_1")
        with self.assertRaises(ValueError):
            await backend.connect(cfg)
        self.assertEqual(provider.models, [])

    async def test_invalid_config_is_refused_before_anything_opens(self) -> None:
        provider = FakeProvider()
        backend = xr.XaiRealtimeBackend(provider)
        with self.assertRaises(ValueError):
            await backend.connect(SessionConfig(model="grok-voice-3.0", instructions="x", voice="eve", language="es"))
        self.assertEqual(provider.models, [])

    async def test_rejected_session_update_fails_the_connect(self) -> None:
        provider = FakeProvider(refuse_update=True)
        backend = xr.XaiRealtimeBackend(provider)
        with self.assertRaisesRegex(ort.ProviderConnectError, "invalid_value: bad tools"):
            await backend.connect(CFG)
        self.assertTrue(provider.last.closed)

    async def test_options_reach_the_session_update(self) -> None:
        provider = FakeProvider()
        backend = xr.XaiRealtimeBackend(provider, transcription_model=None, reasoning_effort="none")
        await backend.connect(CFG)
        self.assertEqual(provider.last.sent[0], xc.session_update(CFG, transcription_model=None, reasoning_effort="none"))
        await backend.close()


class ImageTest(BackendTestCase):
    async def test_images_are_dropped_and_nothing_is_sent(self) -> None:
        with self.assertLogs("jarvis.live.xai_realtime", "WARNING"):
            self.assertFalse(await self.backend.send_image(b"\xff\xd8\xff\xe0" + bytes(60)))
        await self.backend.clear_images()
        self.assertEqual(self.provider.last.after_handshake(), [])
        self.assertEqual(self.backend.images_dropped, 1)


class TextTest(BackendTestCase):
    async def test_context_is_a_system_item_without_a_response(self) -> None:
        await self.backend.send_text("screen shared", "context")
        self.assertEqual(self.provider.last.after_handshake(), [oc.notify_text("screen shared")])

    async def test_user_text_asks_for_a_response(self) -> None:
        await self.backend.send_text("hello", "user")
        self.assertEqual(self.provider.last.after_handshake(), [oc.user_text("hello"), oc.response_create()])

    async def test_notify_waits_for_idle_then_asks_for_a_response(self) -> None:
        transport = self.provider.last
        transport.push(created("r1"), audio_delta("r1", "a1", 4800))
        await self.wait_for(lambda: bool(self.of(AudioOut)))
        await self.backend.send_text("job done", "notify")
        self.assertEqual(transport.after_handshake(), [])
        transport.push(done("r1"))
        await self.wait_for(lambda: len(transport.after_handshake()) == 2)
        self.assertEqual(transport.after_handshake(), [oc.notify_text("job done"), oc.response_create()])


class ToolResultTest(BackendTestCase):
    async def test_verified_click_keeps_the_plain_xai_response_request(self) -> None:
        await self.tool_call()
        result = {"verified": True, "acknowledgment": "Pressed 7."}
        self.assertTrue(await self.backend.send_tool_result("call_1", "click", result, "when_idle"))
        self.assertEqual(self.provider.last.after_handshake()[-1], {"type": "response.create"})

    async def test_result_carries_a_client_id_and_asks_for_a_reply(self) -> None:
        await self.tool_call()
        self.assertTrue(await self.backend.send_tool_result("call_1", "get_weather", {"temp": 21}, "when_idle"))
        output, request = self.provider.last.after_handshake()
        self.assertRegex(output["item"].pop("id"), r"^fco_[0-9a-f]{16}$")
        self.assertEqual((output, request), (oc.tool_result("call_1", {"temp": 21}), oc.response_create()))
        self.assertFalse(await self.backend.send_tool_result("call_1", "get_weather", {"temp": 22}, "when_idle"))

    async def test_unheard_reply_removes_the_call_and_its_output(self) -> None:
        transport = self.provider.last
        await self.tool_call()
        await self.backend.send_tool_result("call_1", "get_weather", {"temp": 21}, "when_idle")
        output_id = transport.after_handshake()[0]["item"]["id"]
        transport.push(created("r2"), assistant_item("r2", "a2"), audio_delta("r2", "a2", 4800))
        await self.wait_for(lambda: bool(self.of(AudioOut)))
        mark = len(transport.after_handshake())
        await self.backend.interrupt(0, response=None)
        await self.backend.interrupt(1, response=1)
        self.assertEqual(transport.after_handshake()[mark:], [oc.response_cancel()])
        transport.push(done("r2", "cancelled"))
        await self.wait_for(lambda: bool(self.of(ToolResultRemoved)))
        await asyncio.sleep(0.01)
        self.assertEqual(
            transport.after_handshake()[mark:],
            [oc.response_cancel(), oc.item_delete("a2"), oc.item_delete("fc_call_1"), oc.item_delete(output_id)],
        )
        self.assertEqual([(e.call_id, e.reason) for e in self.of(ToolResultRemoved)], [("call_1", oc.REMOVED_REPLY_CUT)])

    async def test_a_discard_records_queued_results_with_their_ids(self) -> None:
        transport = self.provider.last
        transport.push(created("r1"), audio_delta("r1", "a1", 4800))
        await self.wait_for(lambda: bool(self.of(AudioOut)))
        call = load_synthetic("tool_call")[3]
        transport.push({**call, "response_id": "r1", "call_id": "call_1", "item_id": "fc_call_1"})
        await self.wait_for(lambda: bool(self.of(ToolCall)))
        await self.backend.send_tool_result("call_1", "get_weather", {"temp": 21}, "when_idle")  # queued: r1 runs
        self.assertEqual(transport.after_handshake(), [])
        await self.backend.interrupt(0, response=None)
        sent = transport.after_handshake()
        self.assertEqual(sent[0], oc.response_cancel())
        self.assertEqual(sent[1]["item"]["call_id"], "call_1")
        self.assertIn("id", sent[1]["item"])
        self.assertNotIn(oc.response_create(), sent)


class InterruptTest(BackendTestCase):
    async def test_cut_reply_keeps_only_the_heard_words(self) -> None:
        transport = self.provider.last
        transport.push(
            {"type": "conversation.item.added", "previous_item_id": None, "item": {"id": "u1", "type": "message", "role": "user"}},
            created("r1"),
            assistant_item("r1", "a1"),
            {"type": "conversation.item.added", "previous_item_id": "u1", "item": {"id": "a1", "type": "message", "role": "assistant"}},
            transcript_delta("r1", "a1", "One two three four five six seven eight."),
            audio_delta("r1", "a1", 24000 * 2 * 4),  # 4 s
        )
        await self.wait_for(lambda: bool(self.of(AudioOut)))
        mark = len(transport.after_handshake())
        await self.backend.interrupt(1500, response=1)
        self.assertEqual(transport.after_handshake()[mark:], [oc.response_cancel()])
        # The server's own error when it had already cancelled at barge-in does not reach the session.
        transport.push(load_synthetic("errors")[0], done("r1", "cancelled"))
        await self.wait_for(lambda: any(t.cut for t in self.of(Transcript)))
        await asyncio.sleep(0.01)
        sent = transport.after_handshake()[mark:]
        self.assertEqual(sent[:2], [oc.response_cancel(), oc.item_delete("a1")])
        cut = next(t for t in self.of(Transcript) if t.cut)
        self.assertEqual(sent[2], oc.assistant_text(cut.text, "u1"))
        self.assertTrue(cut.text and "eight" not in cut.text)
        self.assertEqual(self.of(Error), [])
        self.assertEqual(dict(self.backend.decoder.ignored_errors), {xc.CANCEL_NOT_ACTIVE: 1})


def function_call(response_id: str, call_id: str) -> list[dict[str, Any]]:
    item_id = f"fc_{call_id}"
    return [
        {
            "type": "response.output_item.added",
            "response_id": response_id,
            "output_index": 0,
            "item": {"id": item_id, "object": "realtime.item", "type": "function_call", "call_id": call_id, "name": "get_weather"},
        },
        {
            "type": "response.function_call_arguments.done",
            "response_id": response_id,
            "item_id": item_id,
            "call_id": call_id,
            "name": "get_weather",
            "arguments": "{}",
        },
    ]


class OpenCallsTest(BackendTestCase):
    """xAI's guide: no response.create until every function call output has been submitted."""

    async def two_calls(self) -> FakeTransport:
        transport = self.provider.last
        transport.push(created("r1"), *function_call("r1", "c1"), *function_call("r1", "c2"), done("r1"))
        await self.wait_for(lambda: len(self.of(ToolCall)) == 2 and bool(self.of(Idle)))
        return transport

    def creates(self, transport: FakeTransport) -> int:
        return transport.after_handshake().count(oc.response_create())

    async def test_notify_and_interrupt_result_wait_for_the_last_open_call(self) -> None:
        transport = await self.two_calls()
        await self.backend.send_text("job done", "notify")
        await asyncio.sleep(0.1)  # past the notify silence
        self.assertEqual(transport.after_handshake(), [oc.notify_text("job done")])
        self.assertTrue(await self.backend.send_tool_result("c1", "get_weather", {"temp": 21}, "interrupt"))
        self.assertEqual(self.creates(transport), 0)
        self.assertTrue(self.backend.decoder.held_response)
        self.assertTrue(await self.backend.send_tool_result("c2", "get_weather", {"temp": 22}, "silent"))
        sent = transport.after_handshake()
        self.assertEqual([e["type"] for e in sent], ["conversation.item.create"] * 3 + ["response.create"])
        self.assertEqual([e["item"].get("call_id") for e in sent[1:3]], ["c1", "c2"])
        self.assertFalse(self.backend.decoder.held_response)

    async def test_typed_text_waits_and_a_when_idle_batch_asks_once(self) -> None:
        transport = await self.two_calls()
        await self.backend.send_text("and tomorrow?", "user")
        self.assertEqual(transport.after_handshake(), [oc.user_text("and tomorrow?")])
        await self.backend.send_tool_result("c1", "get_weather", {"temp": 21}, "when_idle")
        await self.backend.send_tool_result("c2", "get_weather", {"temp": 22}, "when_idle")
        await asyncio.sleep(0.01)
        sent = transport.after_handshake()
        self.assertEqual([e["type"] for e in sent], ["conversation.item.create"] * 3 + ["response.create"])
        self.assertEqual(self.creates(transport), 1)

    async def test_the_request_after_a_cancelled_response_waits_for_its_calls(self) -> None:
        transport = self.provider.last
        transport.push(created("r1"), *function_call("r1", "c1"))
        await self.wait_for(lambda: bool(self.of(ToolCall)))
        await self.backend.send_text("stop, other question", "user")  # cancels r1, asks after its done
        self.assertEqual(transport.after_handshake(), [oc.response_cancel(), oc.user_text("stop, other question")])
        transport.push(done("r1", "cancelled"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await asyncio.sleep(0.01)
        self.assertEqual(self.creates(transport), 0)
        await self.backend.send_tool_result("c1", "get_weather", {"temp": 21}, "silent")
        self.assertEqual(self.creates(transport), 1)

    async def test_a_discard_drops_the_held_request(self) -> None:
        transport = await self.two_calls()
        await self.backend.send_text("hello", "user")
        await self.backend.interrupt(0, response=None)
        self.assertFalse(self.backend.decoder.held_response)
        await self.backend.send_tool_result("c1", "get_weather", {"cancelled": True}, "silent")
        await self.backend.send_tool_result("c2", "get_weather", {"cancelled": True}, "silent")
        self.assertEqual(self.creates(transport), 0)


class ReconnectTest(BackendTestCase):
    async def test_a_drop_opens_a_new_conversation_and_says_so(self) -> None:
        self.provider.last.drop()
        await self.wait_for(lambda: len(self.of(Ready)) == 2)
        self.assertEqual(self.of(Ready)[1].session_id, "sess_1")
        self.assertEqual(self.provider.transports[1].sent, [xc.session_update(CFG)])
        await self.wait_for(lambda: any(e.code == "context_lost" for e in self.of(Error)))


# ---- the real transport, over a fake websockets module ----


class ConnectionClosed(Exception):
    pass


class InvalidHandshake(Exception):
    pass


class FakeConnection:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.inbox: list[Any] = []
        self.closed = False

    async def send(self, text: str) -> None:
        if self.closed:
            raise ConnectionClosed("sent 1000 (OK)")
        self.sent.append(text)

    async def recv(self) -> Any:
        if not self.inbox:
            raise ConnectionClosed("received 1011 (internal error) xai-leaked")
        return self.inbox.pop(0)

    async def close(self) -> None:
        self.closed = True


def fake_websockets(connect) -> dict[str, types.ModuleType]:
    root, asyncio_pkg = types.ModuleType("websockets"), types.ModuleType("websockets.asyncio")
    client, exceptions = types.ModuleType("websockets.asyncio.client"), types.ModuleType("websockets.exceptions")
    client.connect = connect
    exceptions.ConnectionClosed = ConnectionClosed
    exceptions.InvalidHandshake = InvalidHandshake
    return {"websockets": root, "websockets.asyncio": asyncio_pkg, "websockets.asyncio.client": client, "websockets.exceptions": exceptions}


class TransportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.connection = FakeConnection()
        self.secrets = 0

        async def connect(url: str, **kwargs: Any) -> FakeConnection:
            self.calls.append((url, kwargs))
            return self.connection

        self.modules = mock.patch.dict(sys.modules, fake_websockets(connect))
        self.modules.start()
        self.addCleanup(self.modules.stop)

    async def secret(self) -> str:
        self.secrets += 1
        return f"secret-{self.secrets}"

    async def test_connect_uses_a_fresh_secret_in_the_authorization_header(self) -> None:
        factory = xr.XaiRealtimeTransport.factory(self.secret)
        await factory("grok-voice-3.0")
        await factory("grok-voice-3.0")
        url, kwargs = self.calls[1]
        self.assertEqual(url, "wss://api.grok.com/v1/realtime?model=grok-voice-3.0")
        self.assertEqual(kwargs["additional_headers"], {"Authorization": "Bearer secret-2"})
        self.assertEqual(kwargs["max_size"], xr.MAX_MESSAGE_BYTES)
        self.assertGreater(kwargs["logger"].getEffectiveLevel(), 10)  # handshake headers are never logged

    async def test_send_and_recv_json(self) -> None:
        transport = await xr.XaiRealtimeTransport.connect("grok-voice-3.0", self.secret)
        await transport.send(oc.response_create())
        self.assertEqual(self.connection.sent, ['{"type": "response.create"}'])
        self.connection.inbox.append('{"type": "session.created", "session": {"id": "s"}}')
        self.assertEqual(await transport.recv(), {"type": "session.created", "session": {"id": "s"}})

    async def test_a_closed_socket_is_transport_closed_with_secrets_redacted(self) -> None:
        transport = await xr.XaiRealtimeTransport.connect("grok-voice-3.0", self.secret)
        with self.assertRaises(ort.TransportClosed) as caught:
            await transport.recv()
        self.assertNotIn("xai-leaked", str(caught.exception))
        await transport.close()
        with self.assertRaises(ort.TransportClosed):
            await transport.send(oc.response_create())

    async def test_binary_or_non_object_frames_are_errors(self) -> None:
        transport = await xr.XaiRealtimeTransport.connect("grok-voice-3.0", self.secret)
        self.connection.inbox.extend([b"\x00\x01", "[1]"])
        with self.assertRaisesRegex(ValueError, "binary frame"):
            await transport.recv()
        with self.assertRaisesRegex(ValueError, "non-object"):
            await transport.recv()

    async def test_refused_handshake_and_missing_secret(self) -> None:
        async def refuse(url: str, **kwargs: Any) -> FakeConnection:
            raise InvalidHandshake("server rejected WebSocket connection: HTTP 401")

        sys.modules["websockets.asyncio.client"].connect = refuse
        with self.assertRaisesRegex(ort.ProviderConnectError, "HTTP 401"):
            await xr.XaiRealtimeTransport.connect("grok-voice-3.0", self.secret)

        async def empty() -> str:
            return ""

        with self.assertRaisesRegex(ort.ProviderConnectError, "no client secret"):
            await xr.XaiRealtimeTransport.connect("grok-voice-3.0", empty)


if __name__ == "__main__":
    unittest.main()
