"""The talk model on OpenAI Chat Completions, against a stand-in ``openai`` module in sys.modules.

The real package is never imported here: the stand-in has the package's error hierarchy and records
the client it builds and every request.
"""

from __future__ import annotations

import os
import sys
import types
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from jarvis.claude_prices import Usage, estimate_cost
from jarvis.live.local_voice.base import TalkCall, TalkError
from jarvis.providers.local_chat import TALK_TIMEOUT_S
from jarvis.providers.openai_talk import talk_model

from tests.unit.test_openai_chat import fake_openai

MODEL = "gpt-6-luna"
MESSAGES = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "What time is it?"}]
TOOLS = [{"type": "function", "function": {"name": "remember", "description": "Remember.", "parameters": {"type": "object"}}}]


def completion(text: str | None = "It is noon.", calls: tuple[tuple[str, str], ...] = (), *, finish: str = "stop",
               prompt: int = 120, cached: int = 100, output: int = 8) -> SimpleNamespace:
    tool_calls = [SimpleNamespace(id=f"c{i}", type="function", function=SimpleNamespace(name=name, arguments=args))
                  for i, (name, args) in enumerate(calls)] or None
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=tool_calls), finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=output, prompt_tokens_details=SimpleNamespace(cached_tokens=cached)),
    )


def with_chat(module: types.ModuleType) -> types.ModuleType:
    """Give the stand-in's clients ``chat.completions.create``, answered from ``module.pending``."""
    base = module.AsyncOpenAI

    class Completions:
        async def create(self, **request: Any) -> Any:
            module.requests.append(request)  # type: ignore[attr-defined]
            outcome = module.pending.pop(0)  # type: ignore[attr-defined]
            if callable(outcome):
                outcome = outcome(module)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

    class AsyncOpenAI(base):  # type: ignore[misc, valid-type]
        def __init__(self, **kwargs: Any) -> None:
            if not os.environ.get("OPENAI_API_KEY"):
                raise module.OpenAIError("The api_key client option must be set")  # type: ignore[attr-defined]
            super().__init__(**kwargs)
            self.chat = SimpleNamespace(completions=Completions())

    module.AsyncOpenAI = AsyncOpenAI  # type: ignore[attr-defined]
    return module


class OpenAITalkTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict(os.environ))
        os.environ["OPENAI_API_KEY"] = "test-openai-key"
        self.openai = with_chat(fake_openai())
        self.enterContext(mock.patch.dict(sys.modules, {"openai": self.openai}))

    def answer(self, *outcomes: Any) -> None:
        self.openai.pending.extend(outcomes)  # type: ignore[attr-defined]

    async def reply_error(self) -> TalkError:
        with self.assertRaises(TalkError) as caught:
            await talk_model(MODEL).reply(MESSAGES, TOOLS)
        return caught.exception

    async def test_a_streamed_answer_is_handed_over_as_it_comes(self) -> None:
        def chunk(content: str | None = None, *, calls: Any = None, finish: str | None = None, usage: Any = None) -> Any:
            choices = [] if usage else [{"delta": {"content": content, "tool_calls": calls}, "finish_reason": finish}]
            return SimpleNamespace(model_dump=lambda: {"choices": choices, "usage": usage})

        class Stream:
            async def __aenter__(self) -> Any:
                return self

            async def __aexit__(self, *_: Any) -> None:
                return None

            async def __aiter__(self) -> Any:
                yield chunk("Let me ")
                yield chunk("look.")
                yield chunk(calls=[{"index": 0, "id": "c1", "function": {"name": "remember", "arguments": '{"fa'}}])
                yield chunk(calls=[{"index": 0, "function": {"arguments": 'ct": "x"}'}}], finish="tool_calls")
                yield chunk(usage={"prompt_tokens": 100, "completion_tokens": 9, "prompt_tokens_details": {"cached_tokens": 40}})

        self.answer(Stream())
        heard: list[str] = []
        reply = await talk_model(MODEL).reply(MESSAGES, TOOLS, heard.append)
        self.assertEqual(heard, ["Let me ", "look."])
        self.assertEqual((reply.text, reply.finish), ("Let me look.", "tool_use"))
        self.assertEqual([(c.name, c.args) for c in reply.calls], [("remember", {"fact": "x"})])
        self.assertEqual((reply.usage.input_tokens, reply.usage.cache_read_input_tokens, reply.usage.output_tokens), (60, 40, 9))
        (request,) = self.openai.requests  # type: ignore[attr-defined]
        self.assertEqual((request["stream"], request["stream_options"]), (True, {"include_usage": True}))

    async def test_check_builds_the_client(self) -> None:
        talk = talk_model(MODEL)
        await talk.check()
        (client,) = self.openai.clients  # type: ignore[attr-defined]
        self.assertEqual(client.kwargs, {"timeout": TALK_TIMEOUT_S, "max_retries": 0})
        self.answer(completion())
        await talk.reply(MESSAGES, [])
        self.assertEqual(len(self.openai.clients), 1)  # type: ignore[attr-defined]
        self.assertEqual((talk.provider, talk.model), ("openai", MODEL))

    async def test_missing_package(self) -> None:
        with mock.patch.dict(sys.modules, {"openai": None}):  # None in sys.modules makes the import fail
            with self.assertRaises(TalkError) as caught:
                await talk_model(MODEL).check()
        self.assertEqual(caught.exception.reason, "the openai package is not installed: pip install openai==3.42.1")

    async def test_missing_key(self) -> None:
        del os.environ["OPENAI_API_KEY"]
        with self.assertRaises(TalkError) as caught:
            await talk_model(MODEL).check()
        self.assertEqual(caught.exception.reason, "the talk model has no OpenAI key: set OPENAI_API_KEY")
        self.assertIsNone(caught.exception.__context__)

    async def test_request_shape(self) -> None:
        self.answer(completion(), completion())
        await talk_model(MODEL).reply(MESSAGES, TOOLS)
        await talk_model(MODEL).reply(MESSAGES, [])
        first, second = self.openai.requests  # type: ignore[attr-defined]
        self.assertEqual(first, {"model": MODEL, "messages": MESSAGES, "tools": TOOLS, "max_completion_tokens": 512, "reasoning_effort": "none"})
        self.assertEqual(second, {"model": MODEL, "messages": MESSAGES, "max_completion_tokens": 512})

    async def test_answer_usage_and_cost(self) -> None:
        self.answer(completion("  It is noon.  ", (("remember", '{"fact": "noon", "x": null}'), ("remember", "[1]")), finish="tool_calls"))
        with self.assertLogs("jarvis.providers.openai_talk", "INFO"):
            reply = await talk_model(MODEL).reply(MESSAGES, TOOLS)
        self.assertEqual(reply.text, "It is noon.")
        self.assertEqual(reply.calls, (TalkCall("remember", {"fact": "noon"}), TalkCall("remember", {})))
        self.assertEqual(reply.finish, "tool_use")
        usage = Usage(input_tokens=20, output_tokens=8, cache_read_input_tokens=100)
        self.assertEqual(reply.usage, usage)
        self.assertEqual(reply.cost_usd, estimate_cost(MODEL, usage))
        self.assertGreater(reply.cost_usd or 0, 0)

    async def test_an_unpriced_model_has_no_cost(self) -> None:
        self.answer(completion())
        reply = await talk_model("gpt-unknown").reply(MESSAGES, [])
        self.assertIsNone(reply.cost_usd)

    async def test_errors(self) -> None:
        openai: Any = self.openai
        cases = [
            (openai.APITimeoutError(), "the talk model did not answer in time", False),
            (openai.RateLimitError(), "the talk model is busy right now", False),
            (openai.APIStatusError(400, body={"message": "This model's maximum context length is 8192 tokens", "code": "context_length_exceeded"}),
             f"the prompt is longer than the talk model {MODEL} can read", True),
            (openai.APIStatusError(400, body={"message": "bad tool schema"}), "the talk model returned an error (400)", False),
            (openai.APIStatusError(503), "the talk model returned an error (503)", False),
            (openai.APIConnectionError(), "the talk model could not be reached", False),
        ]
        for error, sentence, too_long in cases:
            with self.subTest(sentence=sentence):
                self.answer(error)
                with self.assertLogs("jarvis.providers.openai_talk", "WARNING"):
                    exc = await self.reply_error()
                self.assertEqual((exc.reason, exc.too_long), (sentence, too_long))

    async def test_no_choices(self) -> None:
        self.answer(SimpleNamespace(choices=[], usage=None))
        self.assertEqual((await self.reply_error()).reason, "the talk model gave an answer Jarvis cannot read")


if __name__ == "__main__":
    unittest.main()
