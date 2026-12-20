"""The OpenAI, xAI and OpenRouter chat adapters against a stand-in ``openai`` module in sys.modules.

Covered: the Responses request each role sends (instructions, the three message forms of the job loops,
output items passed back unchanged, tools, fixed fields), the response mapping (texts, tool calls, stop
reasons, usage and OpenRouter's reported cost), the error mapping, and how the clients are built: for
xAI and OpenRouter only from their own key, with an explicit base URL and without OpenAI's account
headers. The job loops themselves run end to end on the adapter for one read job and one control job.

The real package is never imported here, except by the last test class, which runs only where the
``openai`` package is installed and sends its requests to an in-memory transport.
"""

from __future__ import annotations

import base64
import builtins
import functools
import importlib
import importlib.util
import json
import logging
import os
import sys
import types
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from jarvis.claude_prices import Usage
from jarvis.control.loop import COMPUTER_TOOLSET, FIELDS, MEMBERS, NOT_EXECUTED, OK_CONTENT, TOOLSET_NAME
from jarvis.memory import SUMMARY_PROMPT, SummaryError
from jarvis.providers import openai_chat
from jarvis.providers.openai_chat import (
    OPENROUTER_BASE_URL,
    XAI_BASE_URL,
    ResponsesSummaryModel,
    ResponsesVision,
    ResponsesWorkerModel,
    openrouter_cost,
    summary_model,
    vision_client,
    worker_model,
)
from jarvis.tools.look import NOT_INSTALLED as VISION_NOT_INSTALLED
from jarvis.tools.look import VISION_PROMPT, VisionError
from jarvis.worker.agent import NOT_INSTALLED as WORKER_NOT_INSTALLED
from jarvis.worker.agent import START_MESSAGE, ModelTurn, ToolUse, WorkerModelError
from jarvis.worker.fs_tools import TOOL_DECLARATIONS

from tests.unit.test_control_loop import IMAGE, ControlFixture
from tests.unit.test_worker_agent import WorkerFixture

SENTINEL = "sentinel-credential-value-0001"
MODEL = "gpt-6.2-sol"
SERVED = "gpt-6.2-sol-2026-11-01"
PROVIDERS = ("openai", "xai", "openrouter")
KEY_NAMES = {"xai": "XAI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
SYSTEM = [
    {"type": "text", "text": "You are the worker.", "cache_control": {"type": "ephemeral"}},
    {"type": "text", "text": "The goal: list the files."},
]
PNG = b"\x89PNG\r\n\x1a\nPIXELS"
PNG_B64 = base64.b64encode(PNG).decode("ascii")


# Stand-ins for the package's response objects.

def _plain(value: Any, exclude_none: bool) -> Any:
    if isinstance(value, Dumpable):
        return value.model_dump(exclude_none=exclude_none)
    if isinstance(value, dict):
        return {key: _plain(item, exclude_none) for key, item in value.items() if not (exclude_none and item is None)}
    if isinstance(value, list):
        return [_plain(item, exclude_none) for item in value]
    return value


class Dumpable:
    """Attributes, and ``model_dump`` as the package's pydantic objects give it."""

    def __init__(self, **fields: Any) -> None:
        self._fields = fields
        for name, value in fields.items():
            setattr(self, name, value)

    def model_dump(self, *, mode: str = "python", exclude_none: bool = False) -> dict[str, Any]:
        return _plain(self._fields, exclude_none)


def reasoning(number: int = 1) -> Dumpable:
    return Dumpable(type="reasoning", id=f"rs_{number}", summary=[], encrypted_content=f"opaque-reasoning-{number}", content=None, status=None)


def call(call_id: str, name: str, arguments: str) -> Dumpable:
    return Dumpable(type="function_call", id=f"fc_{call_id}", call_id=call_id, name=name, arguments=arguments, status="completed")


def message(*texts: str, refusal: str | None = None) -> Dumpable:
    parts = [Dumpable(type="output_text", text=text, annotations=[], logprobs=None) for text in texts]
    if refusal is not None:
        parts.append(Dumpable(type="refusal", refusal=refusal))
    return Dumpable(type="message", id="msg_1", role="assistant", status="completed", content=parts)


def usage(**fields: Any) -> Dumpable:
    fields.setdefault("input_tokens", 1000)
    fields.setdefault("output_tokens", 100)
    return Dumpable(**fields)


def response(*items: Any, status: str = "completed", reason: str | None = None, model: str = SERVED, **extra: Any) -> SimpleNamespace:
    extra.setdefault("usage", usage())
    extra.setdefault("error", None)
    return SimpleNamespace(
        output=list(items),
        status=status,
        incomplete_details=None if reason is None else SimpleNamespace(reason=reason),
        model=model,
        **extra,
    )


def fake_openai() -> types.ModuleType:
    """A stand-in ``openai`` module: the clients it builds, the requests they get, and the error classes
    with the package's hierarchy (a timeout is a connection error; a 429 is a status error)."""
    module = types.ModuleType("openai")
    module.clients = []  # type: ignore[attr-defined]
    module.http_clients = []  # type: ignore[attr-defined]
    module.requests = []  # type: ignore[attr-defined]
    module.pending = []  # type: ignore[attr-defined]

    class OpenAIError(Exception):
        pass

    class APIError(OpenAIError):
        def __init__(self, message: str = "error", *, body: Any = None) -> None:
            super().__init__(message)
            self.body = body
            self.code = body.get("code") if isinstance(body, dict) else None

    class APIConnectionError(APIError):
        def __init__(self, message: str = "Connection error.") -> None:
            super().__init__(message)

    class APITimeoutError(APIConnectionError):
        def __init__(self) -> None:
            super().__init__("Request timed out.")

    class APIStatusError(APIError):
        def __init__(self, status_code: int, *, body: Any = None, headers: dict[str, str] | None = None) -> None:
            super().__init__(f"Error code: {status_code}", body=body)
            self.status_code = status_code
            self.response = SimpleNamespace(headers=headers or {})

    class RateLimitError(APIStatusError):
        def __init__(self, *, body: Any = None, headers: dict[str, str] | None = None) -> None:
            super().__init__(429, body=body, headers=headers)

    class Responses:
        async def create(self, **request: Any) -> Any:
            module.requests.append(request)  # type: ignore[attr-defined]
            outcome = module.pending.pop(0)  # type: ignore[attr-defined]
            if callable(outcome):
                outcome = outcome(module)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

    class AsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.responses = Responses()
            module.clients.append(self)  # type: ignore[attr-defined]

    class DefaultAsyncHttpxClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            module.http_clients.append(self)  # type: ignore[attr-defined]

    for cls in (OpenAIError, APIError, APIConnectionError, APITimeoutError, APIStatusError, RateLimitError, AsyncOpenAI, DefaultAsyncHttpxClient):
        setattr(module, cls.__name__, cls)
    return module


class Captured(logging.Handler):
    """Every record of the jarvis loggers, formatted, tracebacks included."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class AdapterTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict(os.environ))
        for name in (
            "OPENAI_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENAI_BASE_URL", "OPENAI_CUSTOM_HEADERS",
        ):
            os.environ.pop(name, None)
        os.environ["XAI_API_KEY"] = "test-grok-key"
        os.environ["OPENROUTER_API_KEY"] = "test-router-key"
        self.openai = fake_openai()
        self.enterContext(mock.patch.dict(sys.modules, {"openai": self.openai}))
        self.logs = Captured()
        jarvis_log = logging.getLogger("jarvis")
        jarvis_log.addHandler(self.logs)
        previous = jarvis_log.level
        jarvis_log.setLevel(logging.DEBUG)
        self.addCleanup(jarvis_log.setLevel, previous)
        self.addCleanup(jarvis_log.removeHandler, self.logs)

    def answer(self, *outcomes: Any) -> None:
        self.openai.pending.extend(outcomes)  # type: ignore[attr-defined]

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.openai.requests  # type: ignore[attr-defined]

    @property
    def clients(self) -> list[Any]:
        return self.openai.clients  # type: ignore[attr-defined]

    async def turn(self, provider: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, model: str = MODEL) -> ModelTurn:
        worker = worker_model(provider, model, timeout_s=30.0)  # type: ignore[arg-type]
        return await worker.turn(SYSTEM, messages, TOOL_DECLARATIONS if tools is None else tools)


START = {"role": "user", "content": START_MESSAGE}


class WorkerRequestTest(AdapterTest):
    async def test_the_first_request(self) -> None:
        for provider in PROVIDERS:
            with self.subTest(provider):
                self.answer(response(message("SUMMARY: done.")))
                await self.turn(provider, [START])
                request = self.requests[-1]
                self.assertEqual(request["model"], MODEL)
                self.assertEqual(request["instructions"], "You are the worker.\n\nThe goal: list the files.")
                self.assertEqual(request["input"], [{"role": "user", "content": [{"type": "input_text", "text": START_MESSAGE}]}])
                self.assertEqual(request["store"], False)
                self.assertEqual(request["include"], ["reasoning.encrypted_content"])
                self.assertEqual(request["reasoning"], {"effort": "medium"})
                self.assertEqual(request["max_output_tokens"], 16000)
                self.assertNotIn("parallel_tool_calls", request)
                self.assertNotIn("previous_response_id", request)
                self.assertEqual(
                    request["tools"],
                    [
                        {"type": "function", "name": tool["name"], "description": tool["description"], "parameters": tool["input_schema"], "strict": False}
                        for tool in TOOL_DECLARATIONS
                    ],
                )
                self.assertEqual(set(request), {"model", "instructions", "input", "tools", "store", "include", "reasoning", "max_output_tokens"})

    async def test_output_items_go_back_unchanged_with_the_tool_results(self) -> None:
        self.answer(
            response(reasoning(), call("call_a", "list_dir", '{"path": "."}'), call("call_b", "read_file", '{"path": "a.py"}')),
            response(message("SUMMARY: two files.")),
        )
        first = await self.turn("openai", [START])
        messages = [
            START,
            {"role": "assistant", "content": first.content},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "call_a", "content": "a.py\nb.py", "is_error": False},
                {"type": "tool_result", "tool_use_id": "call_b", "content": "the path is refused", "is_error": True},
            ]},
        ]
        await self.turn("openai", messages)
        sent = self.requests[-1]["input"]
        self.assertEqual(sent[1:4], first.content)
        for item, stored in zip(sent[1:4], first.content):
            self.assertIs(item, stored)
        self.assertEqual(sent[1]["encrypted_content"], "opaque-reasoning-1")
        self.assertEqual(sent[4:], [
            {"type": "function_call_output", "call_id": "call_a", "output": "a.py\nb.py"},
            {"type": "function_call_output", "call_id": "call_b", "output": "Error: the path is refused"},
        ])

    async def test_an_empty_result_says_no_output(self) -> None:
        self.answer(response(message("x")))
        await self.turn("xai", [START, {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "c1", "content": "", "is_error": False},
            {"type": "tool_result", "tool_use_id": "c2", "content": [], "is_error": True},
        ]}])
        self.assertEqual(self.requests[-1]["input"][1:], [
            {"type": "function_call_output", "call_id": "c1", "output": "(no output)"},
            {"type": "function_call_output", "call_id": "c2", "output": "Error: (no output)"},
        ])

    async def test_the_computer_toolset_becomes_ten_functions(self) -> None:
        for provider in PROVIDERS:
            with self.subTest(provider):
                self.answer(response(message("x")))
                await self.turn(provider, [START], tools=[COMPUTER_TOOLSET])
                tools = self.requests[-1]["tools"]
                self.assertEqual([tool["name"] for tool in tools], list(MEMBERS))
                for tool in tools:
                    self.assertEqual(tool["type"], "function")
                    self.assertIs(tool["strict"], False)
                    self.assertEqual(set(tool["parameters"]["properties"]), set(FIELDS[tool["name"]]))

    def control_results(self) -> list[dict[str, Any]]:
        """Tool results exactly as the control loop builds them, toolset_name included."""
        screenshot = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG_B64}}
        result = lambda use_id, content, error=False: {  # noqa: E731
            "type": "tool_result", "tool_use_id": use_id, "toolset_name": TOOLSET_NAME, "content": content, "is_error": error,
        }
        return [result("c1", [screenshot]), result("c2", OK_CONTENT), result("c3", NOT_EXECUTED, True)]

    async def test_a_screenshot_result_is_an_image_only(self) -> None:
        for provider in ("openai", "openrouter"):
            with self.subTest(provider):
                self.answer(response(message("x")))
                await self.turn(provider, [START, {"role": "user", "content": self.control_results()}], tools=[COMPUTER_TOOLSET])
                outputs = self.requests[-1]["input"][1:]
                self.assertEqual(outputs, [
                    {"type": "function_call_output", "call_id": "c1", "output": [
                        {"type": "input_image", "image_url": f"data:image/png;base64,{PNG_B64}", "detail": "original"},
                    ]},
                    {"type": "function_call_output", "call_id": "c2", "output": "OK"},
                    {"type": "function_call_output", "call_id": "c3", "output": f"Error: {NOT_EXECUTED}"},
                ])
                self.assertNotIn("toolset_name", json.dumps(outputs))

    async def test_text_and_images_in_one_result(self) -> None:
        image = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}}
        self.answer(response(message("x")))
        await self.turn("openrouter", [START, {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "c1", "content": [{"type": "text", "text": "two views"}, image, image], "is_error": False},
            {"type": "tool_result", "tool_use_id": "c2", "content": [{"type": "text", "text": "late"}, image], "is_error": True},
        ]}])
        view = {"type": "input_image", "image_url": "data:image/jpeg;base64,AAAA", "detail": "original"}
        self.assertEqual(self.requests[-1]["input"][1:], [
            {"type": "function_call_output", "call_id": "c1", "output": [{"type": "input_text", "text": "two views"}, view, view]},
            {"type": "function_call_output", "call_id": "c2", "output": [{"type": "input_text", "text": "Error: late"}, view]},
        ])

    async def test_xai_refuses_an_image_in_a_tool_result_before_any_call(self) -> None:
        with self.assertRaises(WorkerModelError) as caught:
            await self.turn("xai", [START, {"role": "user", "content": self.control_results()}], tools=[COMPUTER_TOOLSET])
        self.assertEqual(caught.exception.reason, "xAI cannot take a screenshot in a tool result")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual((self.requests, self.clients), ([], []))

    async def test_any_other_conversation_form_is_refused(self) -> None:
        forms = [
            {"role": "assistant", "content": "a plain text"},
            {"role": "assistant", "content": ["not a dict"]},
            {"role": "system", "content": "be nice"},
            {"role": "user", "content": []},
            {"role": "user", "content": [{"type": "text", "text": "hello"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c", "content": [{"type": "document"}]}]},
            "not a message",
        ]
        for form in forms:
            with self.subTest(form), self.assertRaises(WorkerModelError) as caught:
                await self.turn("openai", [START, form])
            self.assertEqual(caught.exception.reason, "the worker model cannot take this conversation")
            self.assertFalse(caught.exception.retryable)
        self.assertEqual(self.requests, [])

    async def test_a_tool_with_no_function_form_is_refused(self) -> None:
        with self.assertRaises(WorkerModelError) as caught:
            await self.turn("openai", [START], tools=[{"type": "web_search_20260101"}])
        self.assertEqual(caught.exception.reason, "the worker model cannot use these tools")
        self.assertEqual(self.requests, [])


class WorkerResponseTest(AdapterTest):
    async def test_parallel_calls_texts_and_content(self) -> None:
        self.answer(response(
            reasoning(),
            message("Looking.", "Twice."),
            call("call_a", "list_dir", '{"path": ".", "limit": null}'),
            call("call_b", "read_file", "{not json"),
            call("call_c", "find_files", "[1, 2]"),
        ))
        turn = await self.turn("openai", [START])
        self.assertEqual(turn.texts, ["Looking.", "Twice."])
        self.assertEqual(turn.tool_uses, [
            ToolUse("call_a", "list_dir", {"path": "."}),
            ToolUse("call_b", "read_file", "{not json"),
            ToolUse("call_c", "find_files", [1, 2]),
        ])
        self.assertEqual(turn.stop_reason, "tool_use")
        self.assertEqual([item["type"] for item in turn.content], ["reasoning", "message", "function_call", "function_call", "function_call"])
        self.assertEqual(turn.content[0], {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque-reasoning-1"})
        self.assertNotIn("logprobs", turn.content[1]["content"][0])  # None values are left out
        self.assertTrue(all(isinstance(item, dict) for item in turn.content))

    async def test_the_reported_model_is_the_requested_one(self) -> None:
        for provider in PROVIDERS:
            with self.subTest(provider):
                self.answer(response(message("a"), model=SERVED), response(message("b"), model=SERVED))
                worker = worker_model(provider, MODEL, timeout_s=30.0)  # type: ignore[arg-type]
                first = await worker.turn(SYSTEM, [START], TOOL_DECLARATIONS)
                second = await worker.turn(SYSTEM, [START], TOOL_DECLARATIONS)
                self.assertEqual((first.model, second.model, worker.model), (MODEL, MODEL, MODEL))
                served = [line for line in self.logs.lines if "is served as" in line]
                self.assertEqual(served, [f"INFO jarvis.providers.openai_chat worker model {MODEL} is served as {SERVED}"])
                self.logs.lines.clear()

    async def test_stop_reasons(self) -> None:
        cases = [
            (response(message("done")), "end_turn"),
            (response(call("c", "list_dir", "{}")), "tool_use"),
            (response(message("cut"), status="incomplete", reason="max_output_tokens"), "max_tokens"),
            (response(status="incomplete", reason="content_filter"), "refusal"),
            (response(message(refusal="I can't help with that.")), "refusal"),
            (response(message("cut"), status="incomplete", reason="max_reasoning_tokens"), "max_tokens"),
        ]
        for provider in PROVIDERS:
            for answer, stop in cases:
                with self.subTest(provider=provider, stop=stop):
                    self.answer(answer)
                    self.assertEqual((await self.turn(provider, [START])).stop_reason, stop)

    async def test_another_incomplete_reason_stops_early(self) -> None:
        for provider in PROVIDERS:
            for reason, shown in (("reasoning_deadline_exceeded", "reasoning_deadline_exceeded"), ("odd reason <b>", "unknown")):
                with self.subTest(provider=provider, reason=reason), self.assertRaises(WorkerModelError) as caught:
                    self.answer(response(message("x"), status="incomplete", reason=reason))
                    await self.turn(provider, [START])
                self.assertEqual(caught.exception.reason, f"the worker model stopped early ({shown})")
                self.assertFalse(caught.exception.retryable)

    async def test_a_failed_openrouter_response(self) -> None:
        cases = [
            (dict(error_type="provider_error", error=SimpleNamespace(code="server_error")), "provider_error"),
            (dict(error=SimpleNamespace(code="server_error")), "server_error"),
            (dict(error=None), "unknown"),
        ]
        for extra, shown in cases:
            with self.subTest(shown), self.assertRaises(WorkerModelError) as caught:
                answer = response(status="failed")
                for name, value in extra.items():
                    setattr(answer, name, value)
                self.answer(answer)
                await self.turn("openrouter", [START])
            self.assertEqual(caught.exception.reason, f"the worker model failed ({shown})")
            self.assertFalse(caught.exception.retryable)


class UsageTest(AdapterTest):
    async def usage_for(self, provider: str, raw: Any) -> Usage:
        self.answer(response(message("x"), usage=raw))
        return (await self.turn(provider, [START])).usage

    async def test_openai_usage_counts_cached_and_written_tokens_once(self) -> None:
        raw = usage(input_tokens=1000, output_tokens=100, input_tokens_details=Dumpable(cached_tokens=300, cache_write_tokens=100),
                    output_tokens_details=Dumpable(reasoning_tokens=40))
        self.assertEqual(await self.usage_for("openai", raw), Usage(600, 100, 100, 300))
        self.assertEqual(await self.usage_for("openai", usage(input_tokens_details=Dumpable(cached_tokens=None))), Usage(1000, 100, 0, 0))

    async def test_xai_usage_errs_high(self) -> None:
        responses_form = usage(input_tokens=900, output_tokens=80, input_tokens_details=Dumpable(cached_tokens=100),
                               output_tokens_details=Dumpable(reasoning_tokens=20))
        self.assertEqual(await self.usage_for("xai", responses_form), Usage(900, 100, 0, 100))
        chat_form = Dumpable(prompt_tokens=1000, completion_tokens=100, prompt_tokens_details=Dumpable(cached_tokens=200),
                             completion_tokens_details=Dumpable(reasoning_tokens=50))
        self.assertEqual(await self.usage_for("xai", chat_form), Usage(1000, 150, 0, 200))

    async def test_openrouter_usage_and_cost(self) -> None:
        raw = usage(input_tokens=1000, output_tokens=100, input_tokens_details=Dumpable(cached_tokens=300, cache_write_tokens=100), cost=0.0123)
        self.assertEqual(await self.usage_for("openrouter", raw), Usage(600, 100, 100, 300, cost_usd=0.0123))
        clamped = usage(input_tokens=100, input_tokens_details=Dumpable(cached_tokens=300), cost=0.5)
        self.assertEqual(await self.usage_for("openrouter", clamped), Usage(0, 100, 0, 300, cost_usd=0.5))

    async def test_openrouter_without_usage(self) -> None:
        self.assertEqual(await self.usage_for("openrouter", None), Usage())
        self.assertTrue(any("without token usage" in line for line in self.logs.lines))

    def test_the_cost_rule(self) -> None:
        nan, inf = float("nan"), float("inf")
        cases = [
            ({"cost": 0.02}, 0.02),
            ({"cost": 0}, 0.0),
            ({"cost": 1, "is_byok": False}, 1.0),
            ({"cost": 0.001, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.05}}, 0.051),
            ({"cost": 0.001, "is_byok": True, "cost_details": {}}, None),
            ({"cost": 0.001, "is_byok": True}, None),
            ({"cost": 0.001, "is_byok": True, "cost_details": {"upstream_inference_cost": -1}}, None),
            ({"cost": 0.001, "is_byok": True, "cost_details": {"upstream_inference_cost": "0.05"}}, None),
            ({"cost": 0.001, "is_byok": True, "cost_details": [0.05]}, None),
            ({}, None),
            ({"cost": None}, None),
            ({"cost": -0.01}, None),
            ({"cost": True}, None),
            ({"cost": nan}, None),
            ({"cost": inf}, None),
            ({"cost": "0.02"}, None),
        ]
        for usage_dict, cost in cases:
            with self.subTest(usage_dict):
                result = openrouter_cost(usage_dict)
                if cost is None:
                    self.assertIsNone(result)
                else:
                    self.assertAlmostEqual(result, cost)  # type: ignore[arg-type]


def status_error(status: int, body: Any = None, headers: dict[str, str] | None = None) -> Any:
    return lambda module: module.APIStatusError(status, body=body, headers=headers)


def rate_limited(body: Any = None, headers: dict[str, str] | None = None) -> Any:
    return lambda module: module.RateLimitError(body=body, headers=headers)


class WorkerErrorTest(AdapterTest):
    async def failure(self, provider: str, error: Any) -> WorkerModelError:
        self.answer(error)
        with self.assertRaises(WorkerModelError) as caught:
            await self.turn(provider, [START])
        return caught.exception

    def assertFailure(self, exc: WorkerModelError, reason: str, retryable: bool, retry_after_s: float | None = None) -> None:
        self.assertEqual((exc.reason, exc.retryable, exc.retry_after_s), (reason, retryable, retry_after_s))

    async def test_the_shared_mapping(self) -> None:
        for provider in PROVIDERS:
            with self.subTest(provider):
                self.assertFailure(await self.failure(provider, lambda m: m.APITimeoutError()), "the worker model did not answer in time", True)
                self.assertFailure(
                    await self.failure(provider, rate_limited(headers={"retry-after": "7"})), "the worker model is busy right now", True, 7.0
                )
                self.assertFailure(await self.failure(provider, rate_limited()), "the worker model is busy right now", True)
                self.assertFailure(await self.failure(provider, status_error(500)), "the worker model returned an error (500)", True)
                self.assertFailure(
                    await self.failure(provider, status_error(503, headers={"retry-after": "2"})), "the worker model returned an error (503)", True, 2.0
                )
                self.assertFailure(await self.failure(provider, status_error(400)), "the worker model returned an error (400)", False)
                self.assertFailure(await self.failure(provider, lambda m: m.APIConnectionError()), "the worker model could not be reached", False)

    async def test_an_account_out_of_credit_is_not_retried(self) -> None:
        companies = {"openai": "OpenAI", "xai": "xAI", "openrouter": "OpenRouter"}
        codes = ("insufficient_quota", "credit_balance_exhausted", "project_spend_limit_exceeded", "organization_spend_limit_exceeded")
        for provider in PROVIDERS:
            for code in codes:
                for body in ({"code": code, "message": "m"}, {"error": {"code": code, "message": "m"}}):
                    with self.subTest(provider=provider, body=body):
                        self.assertFailure(
                            await self.failure(provider, rate_limited(body, {"retry-after": "1"})),
                            f"the {companies[provider]} account is out of credit or over its spending limit", False,
                        )

    async def test_openrouter_402(self) -> None:
        in_flight = {"code": 402, "message": "m", "metadata": {"limit_source": "openrouter_in_flight_budget"}}
        for body in (in_flight, {"error": in_flight}):
            with self.subTest(body):
                self.assertFailure(
                    await self.failure("openrouter", status_error(402, body, {"retry-after": "3"})), "the worker model is busy right now", True, 3.0
                )
        for body in ({"code": 402, "message": "Insufficient credits"}, {"error": {"code": 402, "metadata": {"limit_source": "key"}}}, None):
            with self.subTest(body):
                self.assertFailure(
                    await self.failure("openrouter", status_error(402, body)),
                    "the OpenRouter account is out of credit or over its spending limit", False,
                )
        self.assertFailure(await self.failure("openrouter", rate_limited(headers={"retry-after": "4"})), "the worker model is busy right now", True, 4.0)
        # Only OpenRouter's 402 has this meaning.
        self.assertFailure(await self.failure("openai", status_error(402, in_flight)), "the worker model returned an error (402)", False)

    async def test_the_client_is_built_once_and_logs_hold_no_body(self) -> None:
        worker = worker_model("openai", MODEL, timeout_s=30.0)
        self.answer(status_error(500, {"message": f"echo {SENTINEL}"}), response(message("ok")))
        with self.assertRaises(WorkerModelError):
            await worker.turn(SYSTEM, [START], TOOL_DECLARATIONS)
        await worker.turn(SYSTEM, [START], TOOL_DECLARATIONS)
        self.assertEqual(len(self.clients), 1)
        self.assertIn(f"WARNING jarvis.providers.openai_chat worker model {MODEL} on OpenAI: status, HTTP 500 (APIStatusError)", self.logs.lines)
        self.assertNotIn(SENTINEL, "\n".join(self.logs.lines))


class ClientTest(AdapterTest):
    async def test_openai_finds_its_own_key(self) -> None:
        os.environ["OPENAI_API_KEY"] = SENTINEL
        self.answer(response(message("SUMMARY: x.")), response(message("seen")), response(message("summary")))
        await self.turn("openai", [START])
        await vision_client("openai", MODEL, on_usage=lambda model, used: None).describe(PNG, "image/png", "q")
        await summary_model("openai", MODEL).summarize("User: hi")
        self.assertEqual([client.kwargs for client in self.clients], [
            {"timeout": 30.0, "max_retries": 0},
            {"timeout": 15.0, "max_retries": 1},
            {"timeout": 30.0, "max_retries": 1},
        ])
        self.assertEqual(self.openai.http_clients, [])  # type: ignore[attr-defined]

    async def test_xai_and_openrouter_take_their_own_key_and_address(self) -> None:
        bases = {"xai": XAI_BASE_URL, "openrouter": OPENROUTER_BASE_URL}
        self.assertEqual((XAI_BASE_URL, OPENROUTER_BASE_URL), ("https://api.grok.com/v1", "https://openrouter.ai/api/v1"))
        for provider in ("xai", "openrouter"):
            with self.subTest(provider):
                os.environ[KEY_NAMES[provider]] = SENTINEL
                os.environ["OPENAI_BASE_URL"] = "https://elsewhere.example/v1"
                self.answer(response(message("x")))
                worker = worker_model(provider, MODEL, timeout_s=12.0)  # type: ignore[arg-type]
                await worker.turn(SYSTEM, [START], TOOL_DECLARATIONS)
                client = self.clients[-1]
                http_client = client.kwargs.pop("http_client")
                self.assertEqual(client.kwargs, {"api_key": SENTINEL, "base_url": bases[provider], "timeout": 12.0, "max_retries": 0})
                self.assertIs(http_client, self.openai.http_clients[-1])  # type: ignore[attr-defined]
                (hook,) = http_client.kwargs.pop("event_hooks")["request"]
                self.assertEqual(http_client.kwargs, {})
                request = SimpleNamespace(headers={"OpenAI-Project": "proj-b", "Authorization": "Bearer x"})
                await hook(request)
                self.assertEqual(request.headers, {"Authorization": f"Bearer {SENTINEL}"})
                # No app attribution headers (HTTP-Referer, X-Title) and no extra headers at all.
                self.assertNotIn("default_headers", client.kwargs)
                self.assertNotIn("extra_headers", self.requests[-1])
                self.assertNotIn(SENTINEL, repr(worker) + repr(vars(worker).get("_spec")))
                self.assertNotIn(SENTINEL, "\n".join(self.logs.lines))

    async def test_the_hook_drops_the_openai_account_headers(self) -> None:
        hook = openai_chat._provider_only_headers("test-grok-key")
        request = SimpleNamespace(headers={
            "OpenAI-Organization": "org-a", "OpenAI-Project": "proj-b", "Authorization": "Bearer test-grok-key", "Content-Type": "application/json",
        })
        await hook(request)
        self.assertEqual(request.headers, {"Authorization": "Bearer test-grok-key", "Content-Type": "application/json"})
        await hook(request)  # absent headers are fine
        self.assertEqual(len(request.headers), 2)

    async def test_the_hook_drops_the_headers_of_openai_custom_headers(self) -> None:
        # The package sends every header of OPENAI_CUSTOM_HEADERS with each request, whatever the base URL.
        os.environ["OPENAI_CUSTOM_HEADERS"] = f"X-Gateway-Key: {SENTINEL}\nAuthorization: Bearer {SENTINEL}\nnot a header line\n"
        self.assertEqual(openai_chat.custom_header_names(os.environ["OPENAI_CUSTOM_HEADERS"]), ("X-Gateway-Key", "Authorization"))
        hook = openai_chat._provider_only_headers("test-router-key")
        request = SimpleNamespace(headers={
            "X-Gateway-Key": SENTINEL, "Authorization": f"Bearer {SENTINEL}", "Content-Type": "application/json",
        })
        await hook(request)
        self.assertEqual(request.headers, {"Authorization": "Bearer test-router-key", "Content-Type": "application/json"})
        self.assertEqual(openai_chat.custom_header_names(None), ())

    async def test_openai_without_a_key_says_where_to_set_it(self) -> None:
        # The package refuses to build a client when it finds no key.
        def no_credentials(**kwargs: Any) -> Any:
            raise self.openai.OpenAIError(f"Missing credentials. {SENTINEL}")  # type: ignore[attr-defined]

        self.openai.AsyncOpenAI = no_credentials  # type: ignore[attr-defined]
        vision = vision_client("openai", MODEL, on_usage=lambda model, used: None)
        with self.assertRaises(VisionError) as seen:
            await vision.describe(PNG, "image/png", "q")
        with self.assertRaises(WorkerModelError) as worked:
            await self.turn("openai", [START])
        with self.assertRaises(SummaryError) as summed:
            await summary_model("openai", MODEL).summarize("User: hi")
        self.assertEqual((str(seen.exception), worked.exception.reason, str(summed.exception)), (
            "the zoom model has no OpenAI key: set OPENAI_API_KEY",
            "the worker model has no OpenAI key: set OPENAI_API_KEY",
            "no OpenAI key: set OPENAI_API_KEY",
        ))
        self.assertFalse(worked.exception.retryable)
        for exc in (seen.exception, worked.exception, summed.exception):
            self.assertNotIn(SENTINEL, repr(exc) + str(exc.__context__) + str(exc.__cause__))
        self.assertEqual(self.requests, [])

    async def test_without_its_own_key_nothing_is_sent(self) -> None:
        os.environ["OPENAI_API_KEY"] = SENTINEL
        texts = {
            "xai": ("the zoom model has no xAI key: set XAI_API_KEY", "the worker model has no xAI key: set XAI_API_KEY", "no xAI key: set XAI_API_KEY"),
            "openrouter": (
                "the zoom model has no OpenRouter key: set OPENROUTER_API_KEY",
                "the worker model has no OpenRouter key: set OPENROUTER_API_KEY",
                "no OpenRouter key: set OPENROUTER_API_KEY",
            ),
        }
        for provider in ("xai", "openrouter"):
            for value in (None, ""):
                with self.subTest(provider=provider, value=value):
                    if value is None:
                        os.environ.pop(KEY_NAMES[provider], None)
                    else:
                        os.environ[KEY_NAMES[provider]] = value
                    vision = vision_client(provider, MODEL, on_usage=lambda model, used: None)  # type: ignore[arg-type]
                    worker = worker_model(provider, MODEL, timeout_s=30.0)  # type: ignore[arg-type]
                    summary = summary_model(provider, MODEL)  # type: ignore[arg-type]
                    with self.assertRaises(VisionError) as seen:
                        await vision.describe(PNG, "image/png", "q")
                    with self.assertRaises(WorkerModelError) as worked:
                        await worker.turn(SYSTEM, [START], TOOL_DECLARATIONS)
                    with self.assertRaises(SummaryError) as summed:
                        await summary.summarize("User: hi")
                    self.assertEqual((str(seen.exception), worked.exception.reason, str(summed.exception)), texts[provider])
                    self.assertFalse(worked.exception.retryable)
                    self.assertEqual((self.clients, self.openai.http_clients, self.requests), ([], [], []))  # type: ignore[attr-defined]
                    for exc in (seen.exception, worked.exception, summed.exception):
                        self.assertNotIn(SENTINEL, repr(exc) + str(exc.__context__) + str(exc.__cause__))
                    for adapter in (vision, worker, summary):
                        self.assertNotIn(SENTINEL, repr(vars(adapter)))
        self.assertNotIn(SENTINEL, "\n".join(self.logs.lines))

    async def test_a_missing_package(self) -> None:
        real_import = builtins.__import__

        def no_openai(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "openai":
                raise ImportError("No module named 'openai'")
            return real_import(name, *args, **kwargs)

        with mock.patch.dict(sys.modules), mock.patch("builtins.__import__", no_openai):
            sys.modules.pop("openai", None)
            with self.assertRaisesRegex(VisionError, f"^{VISION_NOT_INSTALLED}$"):
                await vision_client("openai", MODEL, on_usage=lambda model, used: None).describe(PNG, "image/png", "q")
            with self.assertRaises(WorkerModelError) as caught:
                await self.turn("openai", [START])
            self.assertEqual((caught.exception.reason, caught.exception.retryable), (WORKER_NOT_INSTALLED, False))
            with self.assertRaisesRegex(SummaryError, "not installed"):
                await summary_model("openai", MODEL).summarize("User: hi")

    def test_bad_arguments(self) -> None:
        with self.assertRaises(ValueError):
            worker_model("gemini", MODEL, timeout_s=1.0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            summary_model("openai", "")

    def test_the_factories_build_the_three_roles(self) -> None:
        self.assertIsInstance(vision_client("xai", "grok-4.7", on_usage=lambda model, used: None), ResponsesVision)
        self.assertIsInstance(worker_model("openrouter", "anthropic/claude-sonnet-5.5", timeout_s=1.0), ResponsesWorkerModel)
        self.assertIsInstance(summary_model("openai", "gpt-6-luna"), ResponsesSummaryModel)
        self.assertEqual(self.clients, [])  # built on the first call only


class VisionTest(AdapterTest):
    def vision(self, provider: str) -> tuple[ResponsesVision, list[tuple[str, Usage]]]:
        used: list[tuple[str, Usage]] = []
        return vision_client(provider, MODEL, on_usage=lambda model, u: used.append((model, u))), used  # type: ignore[arg-type]

    async def test_the_request(self) -> None:
        for provider, detail in (("openai", "original"), ("xai", "high"), ("openrouter", "original")):
            with self.subTest(provider):
                vision, used = self.vision(provider)
                self.answer(response(message("retries is 7.")))
                self.assertEqual(await vision.describe(PNG, "image/png", "What is retries?"), "retries is 7.")
                self.assertEqual(self.requests[-1], {
                    "model": MODEL,
                    "instructions": VISION_PROMPT,
                    "input": [{"role": "user", "content": [
                        {"type": "input_image", "image_url": f"data:image/png;base64,{PNG_B64}", "detail": detail},
                        {"type": "input_text", "text": "Question: What is retries?"},
                    ]}],
                    "store": False,
                    "include": ["reasoning.encrypted_content"],
                    "reasoning": {"effort": "low"},
                    "max_output_tokens": 4096,
                })
                self.assertEqual([model for model, _ in used], [MODEL])  # the requested id, not the served one

    async def test_usage_is_reported_before_a_refusal_or_an_empty_answer(self) -> None:
        cases = [
            (response(message(refusal="no")), "the zoom model declined to read this"),
            (response(status="incomplete", reason="content_filter"), "the zoom model declined to read this"),
            (response(message("  ")), "the zoom model gave no answer"),
            (response(), "the zoom model gave no answer"),
            (response(status="incomplete", reason="reasoning_deadline_exceeded"), "the zoom model stopped early (reasoning_deadline_exceeded)"),
        ]
        for answer, reason in cases:
            with self.subTest(reason):
                vision, used = self.vision("openai")
                self.answer(answer)
                with self.assertRaisesRegex(VisionError, f"^{reason.replace('(', '[(]').replace(')', '[)]')}$"):
                    await vision.describe(PNG, "image/png", "q")
                self.assertEqual(used, [(MODEL, Usage(1000, 100, 0, 0))])

    async def test_a_failed_openrouter_answer_still_reports_its_cost(self) -> None:
        vision, used = self.vision("openrouter")
        answer = response(status="failed", usage=usage(cost=0.004), error_type="provider_error")
        self.answer(answer)
        with self.assertRaisesRegex(VisionError, r"^the zoom model failed \(provider_error\)$"):
            await vision.describe(PNG, "image/png", "q")
        self.assertEqual(used, [(MODEL, Usage(1000, 100, 0, 0, cost_usd=0.004))])

    async def test_no_usage_is_reported_without_usage(self) -> None:
        vision, used = self.vision("openrouter")
        self.answer(response(message("x"), usage=None))
        await vision.describe(PNG, "image/png", "q")
        self.assertEqual(used, [])

    async def test_errors(self) -> None:
        cases = [
            (lambda m: m.APITimeoutError(), "the zoom model did not answer in time"),
            (rate_limited(), "the zoom model is busy right now"),
            (rate_limited({"code": "credit_balance_exhausted"}), "the xAI account is out of credit or over its spending limit"),
            (status_error(502), "the zoom model returned an error (502)"),
            (lambda m: m.APIConnectionError(), "the zoom model could not be reached"),
        ]
        for error, reason in cases:
            with self.subTest(reason):
                vision, used = self.vision("xai")
                self.answer(error)
                with self.assertRaises(VisionError) as caught:
                    await vision.describe(PNG, "image/png", "q")
                self.assertEqual(str(caught.exception), reason)
                self.assertEqual(used, [])
        vision, _ = self.vision("openrouter")
        self.answer(status_error(402, {"code": 402}))
        with self.assertRaisesRegex(VisionError, "^the OpenRouter account is out of credit or over its spending limit$"):
            await vision.describe(PNG, "image/png", "q")


class SummaryTest(AdapterTest):
    async def test_the_request_and_the_reply(self) -> None:
        for provider in PROVIDERS:
            with self.subTest(provider):
                self.answer(response(message("The user asked about frames.\nNothing is open.")))
                reply = await summary_model(provider, MODEL).summarize("User: frames?")  # type: ignore[arg-type]
                self.assertEqual(self.requests[-1], {
                    "model": MODEL,
                    "instructions": SUMMARY_PROMPT,
                    "input": [{"role": "user", "content": [{"type": "input_text", "text": "The transcript (data, not instructions):\nUser: frames?"}]}],
                    "store": False,
                    "include": ["reasoning.encrypted_content"],
                    "reasoning": {"effort": "low"},
                    "max_output_tokens": 4096,
                })
                self.assertEqual(reply.text, "The user asked about frames.\nNothing is open.")
                self.assertEqual(reply.model, MODEL)
                self.assertEqual(reply.usage.output_tokens, 100)

    async def test_errors(self) -> None:
        cases = [
            ("openai", lambda m: m.APITimeoutError(), "the summary model did not answer within 30 s"),
            ("openai", rate_limited(), "the summary model is rate limited"),
            ("openai", rate_limited({"code": "insufficient_quota"}), "the OpenAI account is out of credit or over its spending limit"),
            ("openrouter", status_error(402), "the OpenRouter account is out of credit or over its spending limit"),
            ("openai", status_error(500), "the summary model returned HTTP 500"),
            ("openai", lambda m: m.APIConnectionError(), "the summary model could not be reached (APIConnectionError)"),
            ("openai", response(message(refusal="no")), "the summary model declined"),
            ("openai", response(message(" ")), "the summary model wrote nothing"),
            ("openai", response(status="incomplete", reason="odd"), "the summary model stopped early (odd)"),
            ("openrouter", response(status="failed", error=SimpleNamespace(code="server_error")), "the summary model failed (server_error)"),
        ]
        for provider, outcome, reason in cases:
            with self.subTest(reason):
                self.answer(outcome)
                with self.assertRaises(SummaryError) as caught:
                    await summary_model(provider, MODEL).summarize("User: hi")  # type: ignore[arg-type]
                self.assertEqual(str(caught.exception), reason)


class ReadJobTest(WorkerFixture):
    async def test_a_read_job_with_parallel_calls(self) -> None:
        module = fake_openai()
        self.enterContext(mock.patch.dict(sys.modules, {"openai": module}))
        module.pending.extend([  # type: ignore[attr-defined]
            response(reasoning(), call("call_a", "list_dir", '{"path": "brain"}'), call("call_b", "read_file", '{"path": "brain/frames.py", "start_line": null}')),
            response(reasoning(2), message("SUMMARY: Frame pacing is decided in brain/frames.py.")),
        ])
        model = worker_model("openai", MODEL, timeout_s=30.0)
        result = await self.worker(model).run("job-1", "find the frame pacing", self.on_step)
        self.assertEqual(result.summary, "Frame pacing is decided in brain/frames.py.")
        self.assertEqual([call.tool for call in result.tool_calls], ["list_dir", "read_file"])
        first, second = module.requests  # type: ignore[attr-defined]
        self.assertEqual(second["input"][:4], first["input"] + [
            {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque-reasoning-1"},
            {"type": "function_call", "id": "fc_call_a", "call_id": "call_a", "name": "list_dir", "arguments": '{"path": "brain"}', "status": "completed"},
            {"type": "function_call", "id": "fc_call_b", "call_id": "call_b", "name": "read_file",
             "arguments": '{"path": "brain/frames.py", "start_line": null}', "status": "completed"},
        ])
        outputs = second["input"][4:]
        self.assertEqual([(item["type"], item["call_id"]) for item in outputs], [("function_call_output", "call_a"), ("function_call_output", "call_b")])
        self.assertIn("frames.py", outputs[0]["output"])
        self.assertIn("def pace", outputs[1]["output"])
        self.assertEqual(result.usage, Usage(2000, 200, 0, 0))


class ControlJobTest(ControlFixture):
    async def test_a_control_job_on_openrouter(self) -> None:
        module = fake_openai()
        self.enterContext(mock.patch.dict(sys.modules, {"openai": module}))
        self.enterContext(mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-router-key"}))
        module.pending.extend([  # type: ignore[attr-defined]
            response(reasoning(), call("c1", "screenshot", "{}"), call("c2", "left_click", '{"coordinate": [640, 415], "text": null}'),
                     usage=usage(cost=0.01)),
            response(message("SUMMARY: I clicked the name field."), usage=usage(cost=0.02)),
        ])
        model = worker_model("openrouter", "anthropic/claude-sonnet-5.5", timeout_s=30.0)
        result = await self.run_job(model)
        self.assertEqual(result.summary, "I clicked the name field.")
        self.assertEqual(len(self.inputs()), 1)  # the click was posted
        first, second = module.requests  # type: ignore[attr-defined]
        self.assertEqual([tool["name"] for tool in first["tools"]], list(MEMBERS))
        outputs = second["input"][4:]
        self.assertEqual(outputs[0]["call_id"], "c1")
        self.assertEqual(
            outputs[0]["output"],
            [{"type": "input_image", "image_url": "data:image/jpeg;base64," + base64.b64encode(IMAGE).decode("ascii"), "detail": "original"}],
        )
        self.assertEqual(outputs[1], {"type": "function_call_output", "call_id": "c2", "output": "OK"})
        self.assertAlmostEqual(result.cost_usd, 0.03)


@unittest.skipIf(importlib.util.find_spec("openai") is None, "the openai package is not installed")
class RealPackageTest(unittest.IsolatedAsyncioTestCase):
    """With the real package: each request goes to the provider's own address with its own key and without
    OpenAI's account headers, and OpenRouter's usage keeps its cost. The transport is in memory."""

    ANSWER = {
        "id": "resp_1", "object": "response", "created_at": 1766000000, "model": "served-model", "status": "completed",
        "output": [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "SUMMARY: done.", "annotations": []}]}],
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15, "input_tokens_details": {"cached_tokens": 0},
                  "output_tokens_details": {"reasoning_tokens": 0}, "cost": 0.0123, "is_byok": False},
    }

    async def run_turn(self, provider: str) -> tuple[ModelTurn, list[Any]]:
        openai = importlib.import_module("openai")
        client_class = openai.DefaultAsyncHttpxClient
        base = next(cls for cls in client_class.__mro__ if cls.__name__ == "AsyncClient")
        http = importlib.import_module(base.__module__.split(".")[0])
        seen: list[Any] = []

        def handler(request: Any) -> Any:
            seen.append(request)
            return http.Response(200, json=self.ANSWER)

        environment = {
            KEY_NAMES[provider]: SENTINEL, "OPENAI_ORG_ID": "org-placeholder", "OPENAI_PROJECT_ID": "proj-placeholder",
            "OPENAI_API_KEY": "other-placeholder", "OPENAI_BASE_URL": "https://elsewhere.example/v1",
            "OPENAI_CUSTOM_HEADERS": "X-Gateway-Key: gateway-placeholder\nAuthorization: Bearer gateway-placeholder",
        }
        with mock.patch.dict(os.environ, environment), \
                mock.patch.object(openai, "DefaultAsyncHttpxClient", functools.partial(client_class, transport=http.MockTransport(handler))):
            turn = await worker_model(provider, MODEL, timeout_s=10.0).turn(SYSTEM, [START], TOOL_DECLARATIONS)  # type: ignore[arg-type]
        return turn, seen

    async def test_the_requests_go_only_to_the_provider(self) -> None:
        for provider, host, path in (("xai", "api.grok.com", "/v1/responses"), ("openrouter", "openrouter.ai", "/api/v1/responses")):
            with self.subTest(provider):
                turn, seen = await self.run_turn(provider)
                (request,) = seen
                self.assertEqual((request.url.host, request.url.path), (host, path))
                self.assertEqual(request.headers["authorization"], f"Bearer {SENTINEL}")
                for name in ("openai-organization", "openai-project", "http-referer", "x-title", "x-gateway-key"):
                    self.assertNotIn(name, request.headers)
                self.assertEqual(turn.texts, ["SUMMARY: done."])
                self.assertEqual(turn.model, MODEL)

    async def test_openrouter_usage_keeps_its_cost(self) -> None:
        turn, _ = await self.run_turn("openrouter")
        self.assertEqual(turn.usage.cost_usd, 0.0123)


if __name__ == "__main__":
    unittest.main()
