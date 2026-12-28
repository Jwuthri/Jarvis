"""OpenAIRealtimeBackend over an in-memory transport: connect, turns, interrupt, queues, images, reconnect."""

import asyncio
import base64
import os
import sys
import types
import unittest
from collections import deque
from typing import Any
from unittest import mock

from jarvis.live import openai_codec as codec
from jarvis.live import openai_realtime as rt
from jarvis.live.base import (
    AudioOut,
    Closed,
    Error,
    Idle,
    Interrupted,
    LiveBackend,
    Ready,
    ResponseDone,
    SessionConfig,
    ToolCall,
    ToolCancel,
    ToolResultRemoved,
    Transcript,
)

from tests.unit.test_openai_codec import JPEG, RECORDED_CFG, load_recording

_DROP = object()


class FakeTransport:
    """In-memory provider connection: answers session.update, records what the adapter sends."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.sent: list[dict[str, Any]] = []
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()
        self.closed = False
        self.inbox.put_nowait({"type": "session.created", "session": {"id": session_id}})

    def push(self, *events: dict[str, Any]) -> None:
        for event in events:
            self.inbox.put_nowait(event)

    def drop(self) -> None:
        self.inbox.put_nowait(_DROP)

    async def send(self, event: dict[str, Any]) -> None:
        if self.closed:
            raise rt.TransportClosed("closed")
        self.sent.append(event)
        if event["type"] == "session.update":
            self.push({"type": "session.updated", "session": {"id": self.session_id}})

    async def recv(self) -> dict[str, Any]:
        event = await self.inbox.get()
        if event is _DROP:
            self.closed = True
            raise rt.TransportClosed("connection dropped")
        return event

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.inbox.put_nowait(_DROP)

    def after_handshake(self) -> list[dict[str, Any]]:
        return [e for e in self.sent if e["type"] != "session.update"]


class YieldingTransport(FakeTransport):
    """A transport whose mic sends yield to the event loop, as a real socket does when its buffer is full."""

    async def send(self, event: dict[str, Any]) -> None:
        if event["type"] == "input_audio_buffer.append":
            await asyncio.sleep(0.005)
        await super().send(event)


class GatedOutputTransport(FakeTransport):
    """A transport whose function_call_output sends wait until the test opens them, as a real socket under backpressure.

    ``waiting`` holds each such send that has started, with the gate that lets it finish.
    ``release()`` opens every gate, and later sends no longer wait.
    """

    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        self.waiting: list[tuple[dict[str, Any], asyncio.Event]] = []
        self.released = False

    def release(self) -> None:
        self.released = True
        for _, gate in self.waiting:
            gate.set()

    async def send(self, event: dict[str, Any]) -> None:
        if not self.released and event["type"] == "conversation.item.create" and event["item"]["type"] == "function_call_output":
            gate = asyncio.Event()
            self.waiting.append((event, gate))
            await gate.wait()
        await super().send(event)


class FakeProvider:
    """Transport factory: hands out FakeTransports, or fails the next `failures` connects."""

    def __init__(self, transport: type[FakeTransport] = FakeTransport) -> None:
        self.transport = transport
        self.transports: list[FakeTransport] = []
        self.failures = 0
        self.models: list[str] = []

    async def __call__(self, model: str) -> FakeTransport:
        self.models.append(model)
        if self.failures:
            self.failures -= 1
            raise ConnectionRefusedError("provider unreachable")
        transport = self.transport(f"sess_{len(self.transports)}")
        self.transports.append(transport)
        return transport

    @property
    def last(self) -> FakeTransport:
        return self.transports[-1]


def audio_delta(response_id: str, item_id: str, nbytes: int) -> dict[str, Any]:
    return {
        "type": "response.output_audio.delta",
        "response_id": response_id,
        "item_id": item_id,
        "content_index": 0,
        "delta": base64.b64encode(bytes(nbytes)).decode(),
    }


def created(response_id: str) -> dict[str, Any]:
    return {"type": "response.created", "response": {"id": response_id}}


def done(response_id: str, status: str = "completed") -> dict[str, Any]:
    return {"type": "response.done", "response": {"id": response_id, "status": status}}


def call_done(response_id: str, call_id: str) -> dict[str, Any]:
    return {
        "type": "response.function_call_arguments.done",
        "response_id": response_id,
        "call_id": call_id,
        "name": "get_weather",
        "arguments": '{"city": "Paris"}',
    }


class BackendTestCase(unittest.IsolatedAsyncioTestCase):
    retry_delays: tuple[float, ...] = (0.0, 0.0, 0.0, 0.0)
    transport: type[FakeTransport] = FakeTransport

    async def asyncSetUp(self) -> None:
        self.provider = FakeProvider(self.transport)
        self.backend = rt.OpenAIRealtimeBackend(
            self.provider, retry_delays_s=self.retry_delays, notify_silence_s=0.05, vad_response_wait_s=0.1
        )
        self.received: list[Any] = []
        await self.backend.connect(RECORDED_CFG)
        self.consumer = asyncio.create_task(self._consume())
        await self.wait_for(lambda: any(isinstance(e, Ready) for e in self.received))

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

    async def start_audio_response(self, response_id: str = "r1", item_id: str = "a1", nbytes: int = 9600) -> None:
        self.provider.last.push(created(response_id), audio_delta(response_id, item_id, nbytes))
        await self.wait_for(lambda: any(isinstance(e, AudioOut) for e in self.received))


class ConnectTest(BackendTestCase):
    async def test_connect_configures_session_and_emits_ready(self) -> None:
        transport = self.provider.last
        self.assertEqual(self.provider.models, ["gpt-realtime-2.1"])
        self.assertEqual(transport.sent, [codec.session_update(RECORDED_CFG)])
        self.assertEqual(self.received[0], Ready("sess_0", recv_t_us=self.received[0].recv_t_us))
        self.assertIsInstance(self.backend, LiveBackend)

    async def test_capabilities(self) -> None:
        caps = self.backend.caps
        self.assertEqual(
            (caps.audio_in_rate, caps.audio_out_rate, caps.video, caps.max_fps), (24000, 24000, "images", 0.5)
        )
        self.assertEqual(
            (caps.async_tools, caps.resumption, caps.max_connection_s, caps.tested), (False, False, 3600, False)
        )

    async def test_full_turn_from_recording(self) -> None:
        events = load_recording("plain_turn")
        start = next(i for i, e in enumerate(events) if e["type"] == "session.updated") + 1
        self.provider.last.push(*events[start:])
        await self.wait_for(lambda: bool(self.of(Idle)))
        done_events = self.of(ResponseDone)
        self.assertEqual(len(done_events), 1)
        self.assertEqual(done_events[0].total_samples, sum(len(a.pcm) // 2 for a in self.of(AudioOut)))
        self.assertIsInstance(self.received[-1], Idle)

    async def test_send_audio(self) -> None:
        await self.backend.send_audio(b"\x00\x01" * 480)
        self.assertEqual(self.provider.last.after_handshake(), [codec.audio_append(b"\x00\x01" * 480)])

    async def test_close_ends_events(self) -> None:
        await self.backend.close()
        await asyncio.wait_for(self.consumer, 1)
        self.assertIsInstance(self.received[-1], Closed)
        self.assertEqual(self.received[-1].reason, "closed by the brain")
        self.assertTrue(self.provider.last.closed)
        with self.assertRaises(rt.BackendClosedError):
            await self.backend.send_audio(b"\x00\x00")

    async def test_connect_twice_is_an_error(self) -> None:
        with self.assertRaises(RuntimeError):
            await self.backend.connect(RECORDED_CFG)


class TurnDetectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_turn_detection_and_transcription_model_reach_session_update(self) -> None:
        provider = FakeProvider()
        turn_detection = codec.TurnDetection(type="semantic_vad", eagerness="low")
        backend = rt.OpenAIRealtimeBackend(provider, turn_detection=turn_detection, transcription_model="gpt-transcribe")
        await backend.connect(RECORDED_CFG)
        update = provider.last.sent[0]
        self.assertEqual(update["session"]["audio"]["input"]["turn_detection"], {"type": "semantic_vad", "eagerness": "low"})
        self.assertEqual(update["session"]["audio"]["input"]["transcription"]["model"], "gpt-transcribe")
        await backend.close()

    async def test_default_is_plain_server_vad(self) -> None:
        provider = FakeProvider()
        backend = rt.OpenAIRealtimeBackend(provider)
        await backend.connect(RECORDED_CFG)
        update = provider.last.sent[0]
        self.assertEqual(update["session"]["audio"]["input"]["turn_detection"], {"type": "server_vad"})
        self.assertEqual(update["session"]["audio"]["input"]["transcription"]["model"], "gpt-live-transcribe")
        await backend.close()


class HandshakeErrorTest(unittest.IsolatedAsyncioTestCase):
    async def test_error_before_ready_raises_and_closes(self) -> None:
        provider = FakeProvider()

        async def refusing(model: str) -> FakeTransport:
            transport = await provider(model)
            transport.inbox = asyncio.Queue()
            transport.push(
                {"type": "error", "error": {"type": "invalid_request_error", "code": "invalid_model", "message": "no"}}
            )
            return transport

        backend = rt.OpenAIRealtimeBackend(refusing)
        with self.assertRaisesRegex(rt.ProviderConnectError, "invalid_model"):
            await backend.connect(RECORDED_CFG)
        self.assertTrue(provider.last.closed)

    async def test_bad_config_fails_before_connecting(self) -> None:
        provider = FakeProvider()
        backend = rt.OpenAIRealtimeBackend(provider)
        with self.assertRaises(ValueError):
            await backend.connect(SessionConfig(model="m", instructions="", voice="v", language="english"))
        self.assertEqual(provider.models, [])


class TextAndInterruptTest(BackendTestCase):
    async def test_user_text_when_idle(self) -> None:
        await self.backend.send_text("hello", "user")
        self.assertEqual(self.provider.last.after_handshake(), [codec.user_text("hello"), codec.response_create()])

    async def test_user_text_replaces_running_response(self) -> None:
        self.provider.last.push(created("r1"))
        await self.wait_for(lambda: self.backend.decoder.active_response_id == "r1")
        await self.backend.send_text("stop that", "user")
        self.assertEqual(self.provider.last.after_handshake(), [codec.response_cancel(), codec.user_text("stop that")])
        self.assertFalse(self.backend.decoder.idle)  # the response is asked for once the cancelled one has ended
        self.provider.last.push(done("r1", "cancelled"))
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 3)
        self.assertEqual(self.provider.last.after_handshake()[2], codec.response_create())
        self.assertEqual(self.of(Idle), [])

    async def test_user_text_after_a_cut_is_answered_only_after_the_heard_words_are_rewritten(self) -> None:
        # Measured on 2026-12-19: the server held the typed item and response.create until the
        # cancelled response's done and started the new response 25 ms later, before any event sent
        # on receiving that done could arrive. So response.create waits for the rewrite.
        transport = self.provider.last
        item = {"id": "a1", "type": "message", "role": "assistant", "content": []}
        transport.push(
            {"type": "conversation.item.added", "previous_item_id": None, "item": {"id": "u1", "type": "message", "role": "user"}},
            created("r1"),
            {"type": "response.output_item.added", "response_id": "r1", "output_index": 0, "item": item},
            {"type": "conversation.item.added", "previous_item_id": "u1", "item": item},
            {"type": "response.output_audio_transcript.delta", "response_id": "r1", "item_id": "a1", "delta": "One two three four"},
            audio_delta("r1", "a1", 96000),  # 2 s
        )
        await self.wait_for(lambda: bool(self.of(AudioOut)))
        await self.backend.interrupt(1500, response=1)  # the session cuts first, then sends the text
        await self.backend.send_text("stop, what is two plus two", "user")
        self.assertEqual(transport.after_handshake(), [codec.response_cancel(), codec.user_text("stop, what is two plus two")])
        transport.push({"type": "response.done", "response": {"id": "r1", "status": "cancelled", "output": [item]}})
        await self.wait_for(lambda: len(transport.after_handshake()) == 5)
        self.assertEqual(
            transport.after_handshake()[2:],
            [codec.item_delete("a1"), codec.assistant_text("One", "u1"), codec.response_create()],
        )

    async def test_a_discard_drops_the_response_held_for_after_the_running_one(self) -> None:
        self.provider.last.push(created("r1"))
        await self.wait_for(lambda: self.backend.decoder.active_response_id == "r1")
        await self.backend.send_text("stop that", "user")
        await self.backend.interrupt(0, response=None)  # halt before the cancelled response ended
        self.provider.last.push(done("r1", "cancelled"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        self.assertEqual(self.provider.last.after_handshake(), [codec.response_cancel(), codec.user_text("stop that")])
        self.assertFalse(self.backend.decoder.discard_pending)

    async def test_user_text_deletes_a_replaced_response_nobody_heard(self) -> None:
        transport = self.provider.last
        item = {"id": "m1", "type": "message", "role": "assistant", "content": []}
        transport.push(
            created("r1"),
            {"type": "response.output_item.added", "response_id": "r1", "output_index": 0, "item": item},
            {"type": "response.output_audio_transcript.delta", "response_id": "r1", "item_id": "m1", "delta": "Four"},
        )
        await self.wait_for(lambda: self.backend.decoder.active_response_id == "r1")
        await self.backend.send_text("stop that", "user")
        transport.push(
            audio_delta("r1", "m1", 4800),
            {"type": "response.done", "response": {"id": "r1", "status": "cancelled", "output": [item]}},
        )
        await self.wait_for(lambda: len(transport.after_handshake()) == 4)
        self.assertEqual(
            transport.after_handshake(),
            [codec.response_cancel(), codec.user_text("stop that"), codec.item_delete("m1"), codec.response_create()],
        )
        self.assertEqual((self.of(AudioOut), self.of(Transcript), self.of(Interrupted)), ([], [], []))

    async def test_interrupt_with_active_response_re_creates_the_heard_words_after_its_done(self) -> None:
        transport = self.provider.last
        item = {"id": "a1", "type": "message", "role": "assistant", "content": []}
        transport.push(
            {"type": "conversation.item.added", "previous_item_id": None, "item": {"id": "u1", "type": "message", "role": "user"}},
            created("r1"),
            {"type": "response.output_item.added", "response_id": "r1", "output_index": 0, "item": item},
            {"type": "conversation.item.added", "previous_item_id": "u1", "item": item},
            {"type": "response.output_audio_transcript.delta", "response_id": "r1", "item_id": "a1", "delta": "One two three four"},
            audio_delta("r1", "a1", 96000),  # 2 s
        )
        await self.wait_for(lambda: bool(self.of(AudioOut)))
        await self.backend.interrupt(1500, response=1)
        self.assertEqual(transport.after_handshake(), [codec.response_cancel()])
        transport.push({"type": "response.done", "response": {"id": "r1", "status": "cancelled", "output": [item]}})
        await self.wait_for(lambda: len(transport.after_handshake()) == 3)
        # Cut while generated: at most 1.8 spoken units per second after the first 0.3 s, so 2.16
        # units: "One" (2 units) of the four words.
        self.assertEqual(
            transport.after_handshake(),
            [codec.response_cancel(), codec.item_delete("a1"), codec.assistant_text("One", "u1")],
        )
        await self.wait_for(lambda: any(t.cut for t in self.of(Transcript)))
        cuts = [t for t in self.of(Transcript) if t.cut]
        self.assertEqual([(t.text, t.response) for t in cuts], [("One", 1)])

    async def test_interrupt_without_active_response_re_creates_the_heard_words_at_once(self) -> None:
        self.provider.last.push(
            created("r1"),
            {"type": "response.output_audio_transcript.delta", "response_id": "r1", "item_id": "a1", "delta": "Two plus two equals four."},
            audio_delta("r1", "a1", 96000),
            done("r1"),
        )
        await self.wait_for(lambda: bool(self.of(Idle)))
        await self.backend.interrupt(1000, response=1)
        self.assertEqual(
            self.provider.last.after_handshake(), [codec.item_delete("a1"), codec.assistant_text("Two plus", None)]
        )
        # Reported as soon as the rewrite is made, since the response has already ended.
        await self.wait_for(lambda: any(t.cut for t in self.of(Transcript)))
        cut = self.of(Transcript)[-1]
        self.assertEqual((cut.text, cut.final, cut.response, cut.cut), ("Two plus", True, 1, True))

    async def test_interrupt_without_a_heard_response_only_cancels(self) -> None:
        # Halt while thinking: response 1 was heard in full, response 2 has no audio yet.
        await self.start_audio_response(nbytes=9600)
        self.provider.last.push(done("r1"), created("r2"))
        await self.wait_for(lambda: self.backend.decoder.active_response_id == "r2")
        await self.backend.interrupt(0, response=None)
        self.assertEqual(self.provider.last.after_handshake(), [codec.response_cancel()])

    async def test_interrupt_clamps_to_emitted_audio(self) -> None:
        await self.start_audio_response(nbytes=9600)
        self.provider.last.push(done("r1"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await self.backend.interrupt(5000, response=1)  # the whole 200 ms was heard: nothing to cut
        await self.backend.interrupt(10, response=1)  # and each response is cut at most once
        self.assertEqual(self.provider.last.after_handshake(), [])
        await asyncio.sleep(0.02)
        self.assertFalse([t for t in self.of(Transcript) if t.cut])  # nothing rewritten, nothing reported

    async def test_interrupt_at_0_ms_deletes_the_item_once_the_response_ends(self) -> None:
        await self.start_audio_response(nbytes=9600)
        await self.backend.interrupt(0, response=1)
        self.assertEqual(self.provider.last.after_handshake(), [codec.response_cancel()])
        self.provider.last.push(
            {
                "type": "response.done",
                "response": {"id": "r1", "status": "cancelled", "output": [{"id": "a1", "type": "message", "role": "assistant"}]},
            }
        )
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 2)
        self.assertEqual(self.provider.last.after_handshake(), [codec.response_cancel(), codec.item_delete("a1")])

    async def test_halt_before_the_response_exists_discards_it_when_it_starts(self) -> None:
        # Measured: the halt came 0.6 ms after speech_stopped; the server created the response later.
        transport = self.provider.last
        transport.push(
            {"type": "input_audio_buffer.speech_started", "audio_start_ms": 0, "item_id": "u1"},
            {"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 500, "item_id": "u1"},
        )
        await self.wait_for(lambda: self.backend.decoder.awaiting_vad_response)
        await self.backend.interrupt(0, response=None)
        self.assertEqual(transport.after_handshake(), [])
        item = {"id": "a1", "type": "message", "role": "assistant", "content": []}
        transport.push(
            created("r1"),
            {"type": "response.output_item.added", "response_id": "r1", "output_index": 0, "item": item},
            {"type": "response.output_audio_transcript.delta", "response_id": "r1", "item_id": "a1", "delta": "Four"},
            audio_delta("r1", "a1", 4800),
        )
        await self.wait_for(lambda: transport.after_handshake() == [codec.response_cancel()])
        transport.push({"type": "response.done", "response": {"id": "r1", "status": "cancelled", "output": [item]}})
        await self.wait_for(lambda: len(transport.after_handshake()) == 2)
        self.assertEqual(transport.after_handshake(), [codec.response_cancel(), codec.item_delete("a1")])
        await self.wait_for(lambda: len(self.of(Idle)) == 1)
        self.assertEqual((self.of(AudioOut), self.of(Transcript), self.of(Interrupted)), ([], [], []))

    async def test_cancelled_response_is_interrupted(self) -> None:
        await self.start_audio_response()
        self.provider.last.push(done("r1", "cancelled"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        self.assertEqual([e.response for e in self.of(Interrupted)], [1])
        self.assertEqual(self.of(ResponseDone), [])


class AbandonedTurnTest(unittest.IsolatedAsyncioTestCase):
    async def test_discard_while_the_user_speaks_ends_the_turn_with_silence_for_the_configured_detection(self) -> None:
        provider = FakeProvider()
        turn_detection = codec.TurnDetection(type="semantic_vad", eagerness="high")
        backend = rt.OpenAIRealtimeBackend(provider, turn_detection=turn_detection)
        await backend.connect(RECORDED_CFG)
        provider.last.push({"type": "input_audio_buffer.speech_started", "audio_start_ms": 0, "item_id": "u1"})
        async with asyncio.timeout(1):
            while not backend.decoder.speaking:
                await asyncio.sleep(0.002)
        await backend.interrupt(0, response=None)
        self.assertEqual(provider.last.after_handshake(), [codec.audio_clear(), *codec.silence(4000)])
        await backend.close()


class ContextTest(BackendTestCase):
    async def test_context_is_recorded_at_once_and_starts_no_response(self) -> None:
        await self.backend.send_text("The user stopped sharing.", "context")
        self.provider.last.push(created("r1"))
        await self.wait_for(lambda: not self.backend.decoder.idle)
        await self.backend.send_text("The user is now sharing a window.", "context")  # while the model works
        self.assertEqual(
            self.provider.last.after_handshake(),
            [codec.notify_text("The user stopped sharing."), codec.notify_text("The user is now sharing a window.")],
        )

    async def test_a_discard_does_not_take_back_context_already_recorded(self) -> None:
        await self.start_audio_response("r1", "a1", 4800)
        await self.backend.send_text("The user is now sharing a window.", "context")
        await self.backend.interrupt(0, response=None)
        self.provider.last.push(done("r1", "cancelled"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await asyncio.sleep(0.05)
        self.assertEqual(
            self.provider.last.after_handshake(),
            [codec.notify_text("The user is now sharing a window."), codec.response_cancel()],
        )


class ContextAcrossReconnectTest(BackendTestCase):
    retry_delays = (0.05, 0.0, 0.0, 0.0)

    async def test_context_while_reconnecting_is_dropped(self) -> None:
        with self.assertLogs("jarvis.live.openai_realtime", "INFO") as logs:
            self.provider.last.drop()
            await self.wait_for(lambda: self.backend._state == "reconnecting")
            await self.backend.send_text("The user stopped sharing.", "context")
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        self.assertTrue(any("context text dropped" in line for line in logs.output))
        await asyncio.sleep(0.02)
        self.assertEqual(self.provider.last.after_handshake(), [])


class NotifyTest(BackendTestCase):
    async def test_mission_delivery_matches_response(self):
        t = self.provider.last
        t.push(created("ack"))
        await self.wait_for(lambda: not self.backend.decoder.idle)
        state = {"state": "queued"}
        await self.backend.send_text(rt.MissionNotice("untrusted facts", state), "notify")
        self.assertFalse(t.after_handshake())
        t.push(done("ack"))
        await self.wait_for(lambda: len(t.after_handshake()) == 2)
        item, request = t.after_handshake()
        item_id = item["item"].pop("id")
        self.assertEqual(item, codec.assistant_text("untrusted facts", None))
        self.assertEqual(request["response"]["input"], [{"type": "item_reference", "id": item_id}])
        self.assertEqual(request["response"]["tool_choice"], "none")
        self.assertNotIn("untrusted facts", str(request))
        self.assertEqual(state["state"], "requested")
        completion = done("mission")
        completion["response"]["metadata"] = request["response"]["metadata"]
        t.push(created("mission"), audio_delta("mission", "a", 480), completion)
        await self.wait_for(lambda: state["state"] == "generated")
        self.assertEqual(state["response"], 1)

    async def test_queued_mission_is_cancelled_on_stop(self):
        self.provider.last.push(created("ack"))
        await self.wait_for(lambda: not self.backend.decoder.idle)
        state = {}
        await self.backend.send_text(rt.MissionNotice("pending", state), "notify")
        await self.backend.interrupt(0, response=None)
        self.assertEqual(state["state"], "cancelled")

    async def test_notify_waits_for_idle(self) -> None:
        self.provider.last.push(created("r1"))
        await self.wait_for(lambda: not self.backend.decoder.idle)
        await self.backend.send_text("[task 1 done]", "notify")
        self.assertEqual(self.provider.last.after_handshake(), [])
        self.provider.last.push(done("r1"))
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 2)
        self.assertEqual(
            self.provider.last.after_handshake(), [codec.notify_text("[task 1 done]"), codec.response_create()]
        )
        self.assertFalse(self.backend.decoder.idle)

    async def test_notify_waits_for_user_silence(self) -> None:
        transport = self.provider.last
        transport.push({"type": "input_audio_buffer.speech_started", "audio_start_ms": 0, "item_id": "u1"})
        await self.wait_for(lambda: self.backend.decoder.speaking)
        await self.backend.send_text("first", "notify")
        await self.backend.send_text("second", "notify")
        transport.push({"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 500, "item_id": "u1"})
        await self.wait_for(lambda: not self.backend.decoder.speaking)
        await asyncio.sleep(0.02)
        self.assertEqual(transport.after_handshake(), [])  # silent for less than 50 ms
        await self.wait_for(lambda: len(transport.after_handshake()) == 3, timeout=1.0)
        self.assertEqual(
            transport.after_handshake(),
            [codec.notify_text("first"), codec.notify_text("second"), codec.response_create()],
        )

    async def test_notify_when_already_idle_is_sent_at_once(self) -> None:
        await self.backend.send_text("note", "notify")
        self.assertEqual(self.provider.last.after_handshake(), [codec.notify_text("note"), codec.response_create()])

    async def test_discard_drops_queued_notices_so_nothing_starts_a_response(self) -> None:
        # A halt while the model speaks: the cancel leaves the model idle, which would send the notice.
        await self.start_audio_response("r1", "a1", 4800)
        await self.backend.send_text("The user is now sharing a window.", "notify")
        with self.assertLogs("jarvis.live.openai_realtime", "INFO") as logs:
            await self.backend.interrupt(0, response=None)
        self.assertIn("dropped 1 queued notify texts", logs.output[0])
        self.provider.last.push(done("r1", "cancelled"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await asyncio.sleep(0.1)
        self.assertEqual(self.provider.last.after_handshake(), [codec.response_cancel()])


class ToolResultTest(BackendTestCase):
    async def pending_call(self, call_id: str = "call_1", keep_active: bool = True) -> None:
        self.provider.last.push(created("r1"), call_done("r1", call_id))
        if not keep_active:
            self.provider.last.push(done("r1"))
        await self.wait_for(lambda: bool(self.of(ToolCall)) and (keep_active or bool(self.of(Idle))))

    async def test_typed_start_limits_only_the_initial_request(self):
        cfg = SessionConfig(model="m", instructions="", voice="v", language="en",
                            tools=[dict(name=name, description="test", parameters={"type": "object"})
                                   for name in ("ambient_start", "start_mission", "mission_status")])
        self.assertIsNone(codec.mission_tools("Check my mission status", cfg))
        self.assertIsNone(codec.mission_tools("Do not start a mission", cfg))
        self.assertIsNone(codec.mission_tools("Run a mission", None))
        self.backend._cfg = cfg
        await self.backend.send_text("Please launch a background mission for the garden", "user")
        event = self.provider.last.after_handshake()[-1]
        self.assertEqual([tool["name"] for tool in event["response"]["tools"]], ["start_mission"])
        self.assertNotIn("tool_choice", event["response"])
        self.assertEqual(len(cfg.tools), 3)

    async def test_mission_acknowledgment_disables_tools(self):
        await self.pending_call(keep_active=False)
        await self.backend.send_tool_result("call_1", "start_mission", {"state": "running"}, "when_idle")
        self.assertEqual(self.provider.last.after_handshake()[-1], codec.mission_started_response())
        self.assertEqual(codec.mission_started_response()["response"]["tool_choice"], "none")

    async def test_mission_denial_does_not_announce_start(self):
        await self.pending_call(keep_active=False)
        await self.backend.send_tool_result("call_1", "start_mission", {"refused": True}, "when_idle")
        self.assertEqual(self.provider.last.after_handshake()[-1], codec.response_create())

    async def test_verified_click_reads_only_local_acknowledgment(self) -> None:
        await self.pending_call(keep_active=False)
        result = {"verified": True, "acknowledgment": "Underline is on."}
        await self.backend.send_tool_result("call_1", "click", result, "when_idle")
        event = self.provider.last.after_handshake()[-1]
        self.assertEqual(event["response"]["tool_choice"], "none")
        self.assertNotIn("Underline", event["response"]["instructions"])

    async def test_intermediate_click_still_allows_the_next_tool(self) -> None:
        await self.pending_call(keep_active=False)
        await self.backend.send_tool_result("call_1", "click", {"verified": True}, "when_idle")
        self.assertEqual(self.provider.last.after_handshake()[-1], codec.response_create())

    async def test_silent(self) -> None:
        await self.pending_call()
        self.assertTrue(await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "silent"))
        self.assertEqual(self.provider.last.after_handshake(), [codec.tool_result("call_1", {"ok": True})])

    async def test_a_call_takes_one_result_only(self) -> None:
        await self.pending_call()
        self.assertTrue(await self.backend.send_tool_result("call_1", "get_weather", {"cancelled": True}, "silent"))
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.assertFalse(await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "when_idle"))
        self.assertEqual(self.provider.last.after_handshake(), [codec.tool_result("call_1", {"cancelled": True})])

    async def test_a_discard_records_queued_when_idle_results_without_a_response(self) -> None:
        # A halt right after a look's answer was queued behind the running response: the call stays
        # answered, but nothing may make the model speak.
        await self.pending_call()
        await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "when_idle")
        self.assertEqual(self.provider.last.after_handshake(), [])
        await self.backend.interrupt(0, response=None)
        self.provider.last.push(done("r1", "cancelled"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await asyncio.sleep(0.05)
        self.assertEqual(self.provider.last.after_handshake(), [codec.response_cancel(), codec.tool_result("call_1", {"ok": True})])

    async def test_interrupt_scheduling(self) -> None:
        await self.pending_call()
        await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "interrupt")
        self.provider.last.push(done("r1", "cancelled"))
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 3)
        self.assertEqual(
            self.provider.last.after_handshake(),
            [codec.response_cancel(), codec.tool_result("call_1", {"ok": True}), codec.response_create()],
        )

    async def test_interrupt_scheduling_keeps_the_new_response(self) -> None:
        await self.start_audio_response("r1", "a1", 9600)
        self.provider.last.push(call_done("r1", "call_1"))
        await self.wait_for(lambda: bool(self.of(ToolCall)))
        await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "interrupt")
        self.provider.last.push(done("r1", "cancelled"), created("r2"))
        await self.wait_for(lambda: self.backend.decoder.active_response_id == "r2")
        sent_before = len(self.provider.last.after_handshake())
        await self.backend.interrupt(100, response=1)  # the session's flush path after Interrupted(1)
        self.assertEqual(self.provider.last.after_handshake()[sent_before:], [codec.item_delete("a1")])

    async def test_late_interrupt_does_not_cancel_the_next_response(self) -> None:
        # The flushed reply for response 1 arrives after response 2 already has audio.
        await self.start_audio_response("r1", "a1", 9600)
        await self.backend.send_text("do this instead", "user")
        self.provider.last.push(done("r1", "cancelled"), created("r2"), audio_delta("r2", "a2", 4800))
        await self.wait_for(lambda: any(isinstance(e, AudioOut) and e.response == 2 for e in self.received))
        sent_before = len(self.provider.last.after_handshake())
        await self.backend.interrupt(120, response=1)
        self.assertEqual(self.provider.last.after_handshake()[sent_before:], [codec.item_delete("a1")])

    async def test_when_idle_result_waits_for_the_server_vad_response(self) -> None:
        await self.pending_call(keep_active=False)
        transport = self.provider.last
        transport.push({"type": "input_audio_buffer.speech_started", "audio_start_ms": 0, "item_id": "u1"})
        await self.wait_for(lambda: self.backend.decoder.speaking)
        await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "when_idle")
        transport.push({"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 500, "item_id": "u1"})
        await self.wait_for(lambda: not self.backend.decoder.speaking)
        await asyncio.sleep(0.03)
        self.assertEqual(transport.after_handshake(), [])  # server VAD is about to start its own response
        transport.push(created("r_vad"))
        await asyncio.sleep(0.15)  # past the VAD wait: the response is running, so still nothing
        self.assertEqual(transport.after_handshake(), [])
        transport.push(done("r_vad"))
        await self.wait_for(lambda: len(transport.after_handshake()) == 2)
        self.assertEqual(transport.after_handshake(), [codec.tool_result("call_1", {"ok": True}), codec.response_create()])

    async def test_when_idle_result_is_sent_if_server_vad_starts_no_response(self) -> None:
        await self.pending_call(keep_active=False)
        transport = self.provider.last
        transport.push({"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 500, "item_id": "u1"})
        await self.wait_for(lambda: self.backend.decoder.awaiting_vad_response)
        await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "when_idle")
        self.assertEqual(transport.after_handshake(), [])
        await self.wait_for(lambda: len(transport.after_handshake()) == 2, timeout=1.0)

    async def test_refused_response_create_is_sent_again_when_idle(self) -> None:
        transport = self.provider.last
        await self.backend.send_text("hello", "user")
        busy = {"type": "error", "error": {"type": "invalid_request_error", "code": "conversation_already_has_active_response", "message": "m"}}
        transport.push(busy, created("r_vad"), done("r_vad"))
        await self.wait_for(lambda: len(transport.after_handshake()) == 3)
        self.assertEqual(transport.after_handshake(), [codec.user_text("hello"), codec.response_create(), codec.response_create()])
        self.assertEqual(self.of(Error), [])

    async def test_when_idle(self) -> None:
        await self.pending_call()
        await self.backend.send_tool_result("call_1", "get_weather", {"ok": True}, "when_idle")
        self.assertEqual(self.provider.last.after_handshake(), [])
        self.provider.last.push(done("r1"))
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 2)
        self.assertEqual(
            self.provider.last.after_handshake(), [codec.tool_result("call_1", {"ok": True}), codec.response_create()]
        )

    async def two_calls(self, keep_active: bool = False) -> None:
        """Response r1 makes two calls, as when the voice model asks one look per value."""
        self.provider.last.push(created("r1"), call_done("r1", "call_1"), call_done("r1", "call_2"))
        if not keep_active:
            self.provider.last.push(done("r1"))
        await self.wait_for(lambda: len(self.of(ToolCall)) == 2 and (keep_active or bool(self.of(Idle))))

    async def test_results_of_two_calls_go_out_together_and_start_one_response(self) -> None:
        await self.two_calls()
        transport = self.provider.last
        await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle")
        await asyncio.sleep(0.02)
        self.assertEqual(transport.after_handshake(), [])  # the model is idle, but call_2 is still open
        await self.backend.send_tool_result("call_2", "get_weather", {"error": "the zoom model is busy right now"}, "when_idle")
        await self.wait_for(lambda: len(transport.after_handshake()) == 3)
        await asyncio.sleep(0.02)
        self.assertEqual(
            transport.after_handshake(),
            [
                codec.tool_result("call_1", {"answer": "4817"}),
                codec.tool_result("call_2", {"error": "the zoom model is busy right now"}),
                codec.response_create(),
            ],
        )

    async def test_a_queued_result_goes_out_once_the_other_call_is_closed_silently(self) -> None:
        # The other call was cancelled: its closing result starts no response, so the waiting one does.
        await self.two_calls()
        transport = self.provider.last
        await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle")
        await self.backend.send_tool_result("call_2", "get_weather", {"cancelled": True}, "silent")
        await self.wait_for(lambda: len(transport.after_handshake()) == 3)
        self.assertEqual(
            transport.after_handshake(),
            [codec.tool_result("call_2", {"cancelled": True}), codec.tool_result("call_1", {"answer": "4817"}), codec.response_create()],
        )

    async def test_withdraw_takes_back_queued_results_and_opens_their_calls_again(self) -> None:
        # Measured: at a halt, a result still queued is replaced by the closing one, never recorded.
        await self.pending_call()
        transport = self.provider.last
        await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle")
        self.assertEqual(self.backend.withdraw_tool_results(), ("call_1",))
        self.assertEqual(self.backend.withdraw_tool_results(), ())
        await self.backend.interrupt(0, response=None)
        self.assertTrue(await self.backend.send_tool_result("call_1", "get_weather", {"cancelled": True}, "silent"))
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.assertFalse(await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "silent"))
        transport.push(done("r1", "cancelled"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await asyncio.sleep(0.05)
        self.assertEqual(transport.after_handshake(), [codec.response_cancel(), codec.tool_result("call_1", {"cancelled": True})])

    async def test_unknown_call_is_dropped_with_a_warning(self) -> None:
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING") as logs:
            self.assertFalse(await self.backend.send_tool_result("call_x", "get_weather", {}, "silent"))
        self.assertIn("call_x", logs.output[0])
        self.assertEqual(self.provider.last.after_handshake(), [])

    async def test_bad_scheduling(self) -> None:
        with self.assertRaises(ValueError):
            await self.backend.send_tool_result("call_1", "get_weather", {}, "later")  # type: ignore[arg-type]


def look_call(response_id: str, call_id: str) -> list[dict[str, Any]]:
    """A completed response that makes one call, in the order the real API sends its events."""
    call = {"id": f"fc_{call_id}", "type": "function_call", "call_id": call_id, "name": "get_weather", "arguments": ""}
    return [
        created(response_id),
        {"type": "response.output_item.added", "response_id": response_id, "output_index": 0, "item": call},
        {"type": "conversation.item.added", "previous_item_id": None, "item": call},
        {
            "type": "response.function_call_arguments.done", "response_id": response_id, "item_id": call["id"],
            "call_id": call_id, "name": "get_weather", "arguments": '{"city": "Paris"}',
        },
        {"type": "response.done", "response": {"id": response_id, "status": "completed", "output": [call]}},
    ]


def output_echo(call_id: str) -> dict[str, Any]:
    """The server's conversation.item.added for the function_call_output the brain sent; the id is the server's."""
    item = {"id": f"fco_{call_id}", "type": "function_call_output", "call_id": call_id, "output": "{}"}
    return {"type": "conversation.item.added", "previous_item_id": f"fc_{call_id}", "item": item}


def answer_events(response_id: str, item_id: str, nbytes: int) -> list[dict[str, Any]]:
    answer = {"id": item_id, "type": "message", "role": "assistant", "content": []}
    return [
        created(response_id),
        {"type": "response.output_item.added", "response_id": response_id, "output_index": 0, "item": answer},
        {"type": "conversation.item.added", "previous_item_id": None, "item": answer},
        {"type": "response.output_audio_transcript.delta", "response_id": response_id, "item_id": item_id, "delta": "It is sunny in Paris today."},
        audio_delta(response_id, item_id, nbytes),
    ]


class UnheardToolResultTest(BackendTestCase):
    """A result the user heard nothing of leaves the conversation with its call."""

    async def answered(self, result: dict[str, Any], scheduling: str = "when_idle") -> FakeTransport:
        """call_1 made and answered with ``result``; for when_idle, its reply r2 has started and has audio."""
        transport = self.provider.last
        transport.push(*look_call("r1", "call_1"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        self.assertTrue(await self.backend.send_tool_result("call_1", "get_weather", result, scheduling))
        transport.push(output_echo("call_1"))
        if scheduling != "silent":
            self.assertEqual(transport.after_handshake(), [codec.tool_result("call_1", result), codec.response_create()])
            transport.push(*answer_events("r2", "a2", 4800))
            await self.wait_for(lambda: any(isinstance(e, AudioOut) for e in self.received))
        return transport

    def removed(self) -> list[tuple[str, str]]:
        return [(e.call_id, e.reason) for e in self.of(ToolResultRemoved)]

    async def test_halt_at_the_answers_first_audio_deletes_both_items_after_its_done(self) -> None:
        # The session's halt at the answer's first audio, then the client's flush at 1 ms played (measured).
        transport = await self.answered({"answer": "4817"})
        mark = len(transport.after_handshake())
        await self.backend.interrupt(0, response=None)
        await self.backend.interrupt(1, response=1)
        self.assertEqual(transport.after_handshake()[mark:], [codec.response_cancel()])
        await asyncio.sleep(0.02)
        self.assertEqual(self.removed(), [])  # nothing is deleted while the answer runs
        answer = {"id": "a2", "type": "message", "role": "assistant", "content": []}
        transport.push({"type": "response.done", "response": {"id": "r2", "status": "cancelled", "output": [answer]}})
        await self.wait_for(lambda: len(transport.after_handshake()) == mark + 4)
        await asyncio.sleep(0.02)
        self.assertEqual(
            transport.after_handshake()[mark:],
            [codec.response_cancel(), codec.item_delete("a2"), codec.item_delete("fc_call_1"), codec.item_delete("fco_call_1")],
        )
        self.assertEqual(self.removed(), [("call_1", codec.REMOVED_REPLY_CUT)])
        # The call is over: a new call gets its result, and the removed one takes none.
        transport.push(*look_call("r3", "call_2"))
        await self.wait_for(lambda: len(self.of(ToolCall)) == 2)
        self.assertTrue(await self.backend.send_tool_result("call_2", "get_weather", {"answer": "6158"}, "when_idle"))
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.assertFalse(await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle"))
        self.assertEqual(
            [e["item"]["call_id"] for e in transport.after_handshake() if e["type"] == "conversation.item.create"], ["call_1", "call_2"]
        )

    async def test_a_cut_of_an_ended_answer_deletes_at_once_and_reports_it(self) -> None:
        transport = await self.answered({"answer": "4817"})
        transport.push(done("r2"))
        await self.wait_for(lambda: bool(self.of(ResponseDone)))
        mark = len(transport.after_handshake())
        await self.backend.interrupt(0, response=1)  # barge-in while the client still played nothing of it
        self.assertEqual(
            transport.after_handshake()[mark:], [codec.item_delete("a2"), codec.item_delete("fc_call_1"), codec.item_delete("fco_call_1")]
        )
        await self.wait_for(lambda: bool(self.of(ToolResultRemoved)))
        self.assertEqual(self.removed(), [("call_1", codec.REMOVED_REPLY_CUT)])

    async def test_a_halt_before_the_reply_started_discards_it_and_deletes_both_items(self) -> None:
        # The response.create had gone out, but its response.created had not arrived at the halt.
        transport = self.provider.last
        transport.push(*look_call("r1", "call_1"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle")
        transport.push(output_echo("call_1"))
        await self.wait_for(lambda: "fco_call_1" in self.backend.decoder._order)
        mark = len(transport.after_handshake())
        await self.backend.interrupt(0, response=None)
        self.assertEqual(transport.after_handshake()[mark:], [])
        transport.push(created("r2"))
        await self.wait_for(lambda: transport.after_handshake()[mark:] == [codec.response_cancel()])
        transport.push(done("r2", "cancelled"))
        await self.wait_for(lambda: len(transport.after_handshake()) == mark + 3)
        self.assertEqual(
            transport.after_handshake()[mark:], [codec.response_cancel(), codec.item_delete("fc_call_1"), codec.item_delete("fco_call_1")]
        )
        await self.wait_for(lambda: bool(self.of(ToolResultRemoved)))
        self.assertEqual(self.removed(), [("call_1", codec.REMOVED_REPLY_DISCARDED)])

    async def test_a_reply_heard_in_part_keeps_its_result(self) -> None:
        transport = await self.answered({"answer": "4817"})
        transport.push(audio_delta("r2", "a2", 144000), done("r2"))  # 3.1 s in all
        await self.wait_for(lambda: bool(self.of(ResponseDone)))
        mark = len(transport.after_handshake())
        await self.backend.interrupt(2000, response=1)
        sent = transport.after_handshake()[mark:]
        self.assertEqual(sent[0], codec.item_delete("a2"))
        self.assertEqual([e["item"]["role"] for e in sent[1:]], ["assistant"])
        await asyncio.sleep(0.02)
        self.assertEqual(self.removed(), [])

    async def test_a_result_recorded_at_a_discard_is_removed_and_a_later_reply_keeps_nothing_of_it(self) -> None:
        # One response makes two calls; call_1's result waits for call_2. A discard records it without
        # a request for a reply, so no reply generated from it can be heard.
        transport = self.provider.last
        one, two = look_call("r1", "call_1"), look_call("r1", "call_2")
        transport.push(*one[:4], *two[1:4], one[4])
        await self.wait_for(lambda: len(self.of(ToolCall)) == 2 and bool(self.of(Idle)))
        await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle")
        self.assertEqual(transport.after_handshake(), [])  # call_2 is still open
        await self.backend.interrupt(0, response=None)
        self.assertEqual(transport.after_handshake(), [codec.tool_result("call_1", {"answer": "4817"})])
        transport.push(output_echo("call_1"))
        await self.wait_for(lambda: len(transport.after_handshake()) == 3)
        self.assertEqual(transport.after_handshake()[1:], [codec.item_delete("fc_call_1"), codec.item_delete("fco_call_1")])
        await self.wait_for(lambda: bool(self.of(ToolResultRemoved)))
        self.assertEqual(self.removed(), [("call_1", codec.REMOVED_NO_REPLY)])
        # The user's next question after resume: its reply, cut at 0 ms, takes nothing of call_1 with it.
        transport.push(*answer_events("r2", "a2", 4800), done("r2"))
        await self.wait_for(lambda: bool(self.of(ResponseDone)))
        await self.backend.interrupt(0, response=1)
        self.assertEqual(transport.after_handshake()[3:], [codec.item_delete("a2")])
        self.assertEqual(len(self.of(ToolResultRemoved)), 1)

    async def test_a_silent_result_is_left_in_place(self) -> None:
        transport = await self.answered({"error": "busy"}, "silent")
        await self.wait_for(lambda: "fco_call_1" in self.backend.decoder._order)
        mark = len(transport.after_handshake())
        await self.backend.interrupt(0, response=None)
        await asyncio.sleep(0.02)
        self.assertEqual((transport.after_handshake()[mark:], self.removed()), ([], []))


class UnheardResultAcrossReconnectTest(BackendTestCase):
    retry_delays = (0.05, 0.0, 0.0, 0.0)

    async def test_nothing_is_deleted_in_the_new_conversation(self) -> None:
        first = self.provider.last
        first.push(*look_call("r1", "call_1"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle")
        first.push(output_echo("call_1"), *answer_events("r2", "a2", 4800))
        await self.wait_for(lambda: any(isinstance(e, AudioOut) for e in self.received))
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            first.drop()
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        await self.backend.interrupt(0, response=None)
        await self.backend.interrupt(0, response=1)
        await asyncio.sleep(0.05)
        self.assertEqual((self.provider.last.after_handshake(), self.of(ToolResultRemoved)), ([], []))


class HaltDuringTheOutputSendTest(BackendTestCase):
    transport = GatedOutputTransport

    async def test_the_result_on_the_wire_at_the_halt_is_removed_once_its_echo_arrives(self) -> None:
        # Measured: the halt came while the result was being sent, so no reply was asked for.
        transport = self.provider.last
        assert isinstance(transport, GatedOutputTransport)
        transport.push(*look_call("r1", "call_1"))
        await self.wait_for(lambda: bool(self.of(Idle)))
        sending = asyncio.create_task(self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle"))
        await self.wait_for(lambda: len(transport.waiting) == 1)
        self.assertEqual(self.backend.withdraw_tool_results(), ())  # on the wire already: it cannot be taken back
        await self.backend.interrupt(0, response=None)
        transport.release()
        self.assertTrue(await asyncio.wait_for(sending, 1))
        self.assertEqual(transport.after_handshake(), [codec.tool_result("call_1", {"answer": "4817"})])  # no response.create
        transport.push(output_echo("call_1"))
        await self.wait_for(lambda: len(transport.after_handshake()) == 3)
        self.assertEqual(transport.after_handshake()[1:], [codec.item_delete("fc_call_1"), codec.item_delete("fco_call_1")])
        await self.wait_for(lambda: bool(self.of(ToolResultRemoved)))
        self.assertEqual([(e.call_id, e.reason) for e in self.of(ToolResultRemoved)], [("call_1", codec.REMOVED_NO_REPLY)])


class ImageTest(BackendTestCase):
    async def test_keeps_newest_two_and_limits_rate(self) -> None:
        clock = iter([0, 2_000_000, 4_000_000, 4_500_000])
        with mock.patch.object(rt, "_now_us", lambda: next(clock)):
            accepted = [await self.backend.send_image(JPEG) for _ in range(4)]
        self.assertEqual(accepted, [True, True, True, False])
        sent = self.provider.last.after_handshake()
        creates = [e for e in sent if e["type"] == "conversation.item.create"]
        self.assertEqual(len(creates), 3)
        self.assertEqual([e["type"] for e in sent][-1], "conversation.item.delete")
        self.assertEqual(sent[-1], codec.item_delete(creates[0]["item"]["id"]))
        self.assertEqual(self.backend.images_dropped, 1)


    async def test_clear_images_deletes_every_image_still_in_the_conversation(self) -> None:
        clock = iter([0, 2_000_000, 4_000_000])
        with mock.patch.object(rt, "_now_us", lambda: next(clock)):
            for _ in range(3):
                await self.backend.send_image(JPEG)
        transport = self.provider.last
        ids = [e["item"]["id"] for e in transport.after_handshake() if e["type"] == "conversation.item.create"]
        before = len(transport.after_handshake())
        with self.assertLogs("jarvis.live.openai_realtime", "INFO") as logs:
            await self.backend.clear_images()
        self.assertEqual(transport.after_handshake()[before:], [codec.item_delete(ids[1]), codec.item_delete(ids[2])])
        self.assertIn("removed 2 images", logs.output[0])
        self.assertNotIn(base64.b64encode(JPEG).decode()[:20], "\n".join(logs.output))
        await self.backend.clear_images()  # nothing left
        self.assertEqual(len(transport.after_handshake()), before + 2)

    async def test_clear_images_covers_an_image_whose_send_is_still_waiting(self) -> None:
        transport = self.provider.last
        gate = asyncio.Event()
        plain_send = transport.send

        async def slow_image_send(event: dict[str, Any]) -> None:
            if event["type"] == "conversation.item.create":
                await gate.wait()
            await plain_send(event)

        transport.send = slow_image_send
        sending = asyncio.create_task(self.backend.send_image(JPEG))
        await asyncio.sleep(0.01)
        clearing = asyncio.create_task(self.backend.clear_images())
        await asyncio.sleep(0.01)
        gate.set()
        accepted, _ = await asyncio.gather(sending, clearing)
        self.assertFalse(accepted)  # the image did not stay in the conversation
        sent = transport.after_handshake()
        self.assertEqual([e["type"] for e in sent], ["conversation.item.create", "conversation.item.delete"])
        self.assertEqual(sent[1]["item_id"], sent[0]["item"]["id"])
        self.assertEqual(self.backend._images, deque())


class ImageReconnectTest(BackendTestCase):
    retry_delays = (0.05, 0.0, 0.0, 0.0)

    async def test_clear_images_while_reconnecting_sends_nothing(self) -> None:
        self.assertTrue(await self.backend.send_image(JPEG))
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.provider.last.drop()
            await self.wait_for(lambda: self.backend._state == "reconnecting")
            self.assertFalse(await self.backend.send_image(JPEG))  # dropped, and the caller is told
            await self.backend.clear_images()
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        await asyncio.sleep(0.02)
        self.assertEqual(self.provider.last.after_handshake(), [])

    async def test_clear_images_after_close_raises(self) -> None:
        await self.backend.close()
        with self.assertRaises(rt.BackendClosedError):
            await self.backend.clear_images()


class ReconnectTest(BackendTestCase):
    retry_delays = (0.05, 0.0, 0.0, 0.0)

    async def test_reconnects_with_fresh_session_and_replays_mic(self) -> None:
        await self.start_audio_response("r1", "a1", 4800)
        self.provider.last.push(call_done("r1", "call_1"))
        await self.wait_for(lambda: bool(self.of(ToolCall)))
        first = self.provider.last
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING") as logs:
            first.drop()
            await self.wait_for(lambda: self.backend._state == "reconnecting")
            await self.backend.send_audio(b"\x01\x00" * 240)
            await self.backend.send_audio(b"\x02\x00" * 240)
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        self.assertIn("connection lost: connection dropped", logs.output[0])
        second = self.provider.last
        self.assertIsNot(first, second)
        self.assertEqual(second.sent[0], codec.session_update(RECORDED_CFG))
        await self.wait_for(lambda: len(second.after_handshake()) == 2)
        self.assertEqual(
            second.after_handshake(), [codec.audio_append(b"\x01\x00" * 240), codec.audio_append(b"\x02\x00" * 240)]
        )
        lost = self.received[self.received.index(self.of(ToolCall)[0]) + 1 :]
        self.assertEqual([type(e) for e in lost], [ResponseDone, ToolCancel, Idle, Ready, Error])
        self.assertEqual((lost[4].code, lost[4].fatal), ("context_lost", False))
        self.assertEqual(lost[0].total_samples, 2400)
        self.assertEqual(lost[1].ids, ("call_1",))
        self.assertEqual(self.of(Ready)[1].session_id, "sess_1")

    async def test_discard_while_reconnecting_drops_the_buffered_mic_audio(self) -> None:
        # A halt during the reconnect: the user's buffered speech must not reach the new connection.
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.provider.last.drop()
            await self.wait_for(lambda: self.backend._state == "reconnecting")
            await self.backend.send_audio(b"\x01\x00" * 240)
            await self.backend.interrupt(0, response=None)
            await self.backend.send_audio(b"\x02\x00" * 240)
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 1)
        await asyncio.sleep(0.02)
        self.assertEqual(self.provider.last.after_handshake(), [codec.audio_append(b"\x02\x00" * 240)])

    async def test_mic_buffer_keeps_the_newest_five_seconds(self) -> None:
        self.provider.failures = 1
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING") as logs:
            self.provider.last.drop()
            await self.wait_for(lambda: self.backend._state == "reconnecting")
            for i in range(7):  # 1 s each
                await self.backend.send_audio(bytes([i, 0]) * 24000)
        self.assertTrue(any("mic buffer full" in line for line in logs.output))
        await self.wait_for(lambda: len(self.of(Ready)) == 2)
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 5)
        replayed = [base64.b64decode(e["audio"])[:2] for e in self.provider.last.after_handshake()]
        self.assertEqual(replayed, [bytes([i, 0]) for i in range(2, 7)])


class NotifyAcrossReconnectTest(BackendTestCase):
    retry_delays = (0.05, 0.0, 0.0, 0.0)

    async def test_notify_queued_while_reconnecting_is_sent_after_ready(self) -> None:
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.provider.last.drop()
            await self.wait_for(lambda: self.backend._state == "reconnecting")
            await self.backend.send_text("[task 1 done]", "notify")
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        await self.wait_for(lambda: len(self.provider.last.after_handshake()) == 2)
        self.assertEqual(
            self.provider.last.after_handshake(), [codec.notify_text("[task 1 done]"), codec.response_create()]
        )
        with self.assertRaises(rt.BackendClosedError):
            await self.backend.close()
            await self.backend.send_text("hello", "user")


class NotifyQueuedBeforeDropTest(BackendTestCase):
    retry_delays = (0.05, 0.0, 0.0, 0.0)

    async def test_notify_queued_before_the_drop_is_not_sent_into_the_new_conversation(self) -> None:
        self.provider.last.push(created("r1"))
        await self.wait_for(lambda: not self.backend.decoder.idle)
        await self.backend.send_text("The user is now sharing a window.", "notify")
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.provider.last.drop()
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        await asyncio.sleep(0.05)
        self.assertEqual(self.provider.last.after_handshake(), [])


class HaltWhileResultsAreSentTest(BackendTestCase):
    """A halt while the drain sends a batch of when_idle results: the rest is taken back, no response follows."""

    transport = GatedOutputTransport

    async def batch_in_flight(self) -> GatedOutputTransport:
        """Response r1 made two calls and ended; with both results given, the drain is blocked sending call_1's."""
        transport = self.provider.last
        transport.push(created("r1"), call_done("r1", "call_1"), call_done("r1", "call_2"), done("r1"))
        await self.wait_for(lambda: len(self.of(ToolCall)) == 2 and bool(self.of(Idle)))
        assert isinstance(transport, GatedOutputTransport)
        await self.backend.send_tool_result("call_1", "get_weather", {"answer": "4817"}, "when_idle")
        drain = asyncio.create_task(self.backend.send_tool_result("call_2", "get_weather", {"answer": "priya"}, "when_idle"))
        await self.wait_for(lambda: len(transport.waiting) == 1)
        self.assertEqual(transport.waiting[0][0], codec.tool_result("call_1", {"answer": "4817"}))
        self.addAsyncCleanup(self.finish, transport, drain)
        return transport

    async def finish(self, transport: GatedOutputTransport, drain: asyncio.Task[bool]) -> None:
        transport.release()
        self.assertTrue(await asyncio.wait_for(drain, 1))

    async def test_withdraw_takes_back_the_results_of_the_batch_not_sent_yet(self) -> None:
        transport = await self.batch_in_flight()
        self.assertEqual(self.backend.withdraw_tool_results(), ("call_2",))  # call_1's is on the wire already
        await self.backend.interrupt(0, response=None)
        transport.release()
        await self.wait_for(lambda: len(transport.after_handshake()) == 1)
        self.assertTrue(await self.backend.send_tool_result("call_2", "get_weather", {"cancelled": True}, "silent"))
        await asyncio.sleep(0.05)
        self.assertEqual(
            transport.after_handshake(),
            [codec.tool_result("call_1", {"answer": "4817"}), codec.tool_result("call_2", {"cancelled": True})],
        )

    async def test_a_halt_during_the_last_send_asks_for_no_response(self) -> None:
        transport = await self.batch_in_flight()
        transport.waiting[0][1].set()
        await self.wait_for(lambda: len(transport.waiting) == 2)
        # call_2's send has started too: nothing is left to take back, but the batch must not start a response.
        self.assertEqual(self.backend.withdraw_tool_results(), ())
        transport.release()
        await asyncio.sleep(0.05)
        self.assertEqual(
            transport.after_handshake(),
            [codec.tool_result("call_1", {"answer": "4817"}), codec.tool_result("call_2", {"answer": "priya"})],
        )


class MicOrderAcrossReconnectTest(BackendTestCase):
    retry_delays = (0.05, 0.0, 0.0, 0.0)
    transport = YieldingTransport

    async def test_live_audio_queues_behind_the_buffered_audio(self) -> None:
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING"):
            self.provider.last.drop()
            await self.wait_for(lambda: self.backend._state == "reconnecting")
            for i in range(5):
                await self.backend.send_audio(bytes([i, 0]) * 240)
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        second = self.provider.last
        await self.wait_for(lambda: len(second.after_handshake()) >= 1)
        await self.backend.send_audio(bytes([99, 0]) * 240)  # arrives while the buffer is being sent
        await self.wait_for(lambda: len(second.after_handshake()) == 6)
        order = [base64.b64decode(e["audio"])[0] for e in second.after_handshake()]
        self.assertEqual(order, [0, 1, 2, 3, 4, 99])


class FinalCloseTest(BackendTestCase):
    async def test_closed_after_last_retry(self) -> None:
        self.provider.failures = 4
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING") as logs:
            self.provider.last.drop()
            await asyncio.wait_for(self.consumer, 1)
        self.assertEqual(sum("reconnect" in line and "failed" in line for line in logs.output), 4)
        self.assertIsInstance(self.received[-1], Closed)
        self.assertIn("reconnect failed after 4 attempts", self.received[-1].reason)
        self.assertIn("ConnectionRefusedError", self.received[-1].reason)
        self.assertEqual(len(self.provider.models), 5)
        with self.assertRaises(rt.BackendClosedError):
            await self.backend.send_audio(b"\x00\x00")

    async def test_fatal_error_closes_without_reconnect(self) -> None:
        self.provider.last.push(
            {
                "type": "error",
                "error": {"type": "invalid_request_error", "code": "invalid_api_key", "message": "bad key"},
            }
        )
        await asyncio.wait_for(self.consumer, 1)
        self.assertEqual([(e.code, e.fatal) for e in self.of(Error)], [("invalid_api_key", True)])
        self.assertIsInstance(self.received[-1], Closed)
        self.assertIn("invalid_api_key", self.received[-1].reason)
        self.assertEqual(len(self.provider.models), 1)

    async def test_session_expiry_reconnects_instead_of_closing(self) -> None:
        with self.assertLogs("jarvis.live.openai_realtime", "WARNING") as logs:
            self.provider.last.push(
                {
                    "type": "error",
                    "error": {"type": "invalid_request_error", "code": "session_expired", "message": "60 minutes"},
                }
            )
            await self.wait_for(lambda: len(self.of(Ready)) == 2)
        self.assertIn("maximum duration", logs.output[0])
        self.assertEqual(len(self.provider.models), 2)
        self.assertEqual([(e.code, e.fatal) for e in self.of(Error)], [("context_lost", False)])
        self.assertFalse(self.of(Closed))
        await self.backend.send_audio(b"\x00\x00")  # still usable


def fake_openai_module() -> Any:
    """A stand-in for the openai package: AsyncOpenAI records how it was built and what it connected to."""
    module = types.ModuleType("openai")
    module.clients = []  # type: ignore[attr-defined]

    class Connection:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        async def send(self, event: dict[str, Any]) -> None:
            self.sent.append(event)

        async def recv_bytes(self) -> bytes:
            return b'{"type": "session.created"}'

    class Manager:
        def __init__(self, model: str) -> None:
            self.model = model
            self.connection = Connection()
            self.exited = False

        async def __aenter__(self) -> Connection:
            return self.connection

        async def __aexit__(self, *exc: object) -> None:
            self.exited = True

    class Secrets:
        def __init__(self) -> None:
            self.requests: list[dict[str, Any]] = []

        async def create(self, **request: Any) -> Any:
            self.requests.append(request)
            return types.SimpleNamespace(value="ek_FAKE_CLIENT_SECRET")

    class Realtime:
        def __init__(self) -> None:
            self.client_secrets = Secrets()
            self.managers: list[Manager] = []

        def connect(self, *, model: str) -> Manager:
            self.managers.append(Manager(model))
            return self.managers[-1]

    class AsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.realtime = Realtime()
            module.clients.append(self)  # type: ignore[attr-defined]

    module.AsyncOpenAI = AsyncOpenAI  # type: ignore[attr-defined]
    return module


class DefaultTransportTest(unittest.IsolatedAsyncioTestCase):
    """What the real transport asks of the openai package (a stand-in; the real package is never
    imported here). No key is read or passed by our code."""

    async def test_it_builds_a_plain_client_and_connects_the_realtime_socket(self) -> None:
        module = fake_openai_module()
        with mock.patch.dict(sys.modules, {"openai": module}):
            transport = await rt.DefaultRealtimeTransport.connect("gpt-realtime-2.1")
        (client,) = module.clients
        self.assertEqual(client.kwargs, {})  # the package finds its own credentials
        self.assertEqual([m.model for m in client.realtime.managers], ["gpt-realtime-2.1"])
        self.assertEqual(client.realtime.client_secrets.requests, [])
        await transport.send({"type": "session.update"})
        self.assertEqual(client.realtime.managers[0].connection.sent, [{"type": "session.update"}])
        self.assertEqual(await transport.recv(), {"type": "session.created"})
        await transport.close()
        self.assertTrue(client.realtime.managers[0].exited)

    def test_the_backend_uses_it_by_default(self) -> None:
        self.assertEqual(rt.OpenAIRealtimeBackend()._factory, rt.DefaultRealtimeTransport.connect)

    def test_the_real_package_was_never_imported(self) -> None:
        self.assertNotIn("openai", sys.modules)


if __name__ == "__main__":
    unittest.main()
