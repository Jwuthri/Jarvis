"""The talk model on OpenAI, through Chat Completions, for the voice on this Mac.

The voice turns speech into text on this Mac and speaks the answer with macOS; only the text of the
conversation goes to OpenAI. The ``openai`` package is imported inside ``check`` and ``reply``, so this
module imports without it, and the client finds its own key (OPENAI_API_KEY). No key, request body or
answer is ever logged.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

from jarvis.claude_prices import Usage, estimate_cost
from jarvis.live.local_voice.base import OnText, TalkCall, TalkError, TalkReply
from jarvis.providers import neutral
from jarvis.providers.local_chat import TALK_MAX_TOKENS, TALK_TIMEOUT_S, JoinedChunks, answer_text, stop_reason

log = logging.getLogger(__name__)

NOT_INSTALLED = "the openai package is not installed: pip install openai==3.42.1"
NO_KEY = "the talk model has no OpenAI key: set OPENAI_API_KEY"


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _error_words(exc: Any) -> str:
    """The message and code of an error answer, lower case, for matching."""
    body = getattr(exc, "body", None)
    error = body.get("error", body) if isinstance(body, dict) else None
    parts = [str(exc)]
    if isinstance(error, dict):
        parts += [str(error.get("message") or ""), str(error.get("code") or "")]
    parts.append(str(getattr(exc, "code", None) or ""))
    return " ".join(parts).lower()


class OpenAITalkModel:
    """One OpenAI model answering the voice on this Mac (implements ``TalkModel``)."""

    provider = "openai"

    def __init__(self, model: str) -> None:
        if not model:
            raise ValueError("the talk model must not be empty")
        self.model = model
        self._client: Any = None

    def _openai(self) -> Any:
        try:
            import openai  # imported only when the talk model is used
        except ImportError:
            raise TalkError(NOT_INSTALLED) from None
        if self._client is None:
            try:
                self._client = openai.AsyncOpenAI(timeout=TALK_TIMEOUT_S, max_retries=0)
            except openai.OpenAIError:
                pass  # the package finds no key; raised below, so its message is not kept as the context
            if self._client is None:
                raise TalkError(NO_KEY)
        return openai

    async def check(self) -> None:
        self._openai()

    async def reply(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], on_text: OnText | None = None
    ) -> TalkReply:
        openai = self._openai()
        import httpx  # comes with the openai package

        request: dict[str, Any] = {"model": self.model, "messages": messages, "max_completion_tokens": TALK_MAX_TOKENS}
        if tools:
            request["tools"] = tools
            # Luna rejects Chat Completions tools with its default reasoning setting.
            if self.model in ("gpt-6-luna", "gpt-6.1-terra"):
                request["reasoning_effort"] = "none"
        try:
            if on_text is None:
                response = await self._client.chat.completions.create(**request)
            else:
                joined = JoinedChunks(on_text)
                chunks = await self._client.chat.completions.create(**request, stream=True, stream_options={"include_usage": True})
                async with chunks:
                    async for chunk in chunks:
                        joined.add(chunk.model_dump())
                response = json.loads(json.dumps(joined.body()), object_hook=lambda fields: SimpleNamespace(**fields))
        except openai.APITimeoutError:  # a subclass of APIConnectionError: tested first
            log.warning("talk model %s on OpenAI: timeout", self.model)
            raise TalkError("the talk model did not answer in time") from None
        except openai.RateLimitError:
            log.warning("talk model %s on OpenAI: busy, HTTP 429", self.model)
            raise TalkError("the talk model is busy right now") from None
        except openai.APIStatusError as exc:
            log.warning("talk model %s on OpenAI: HTTP %d (%s)", self.model, exc.status_code, type(exc).__name__)
            if exc.status_code == 400 and "context" in _error_words(exc):
                raise TalkError(
                    f"the prompt is longer than the talk model {self.model} can read", too_long=True
                ) from None
            raise TalkError(f"the talk model returned an error ({exc.status_code})") from None
        except openai.APIConnectionError as exc:
            log.warning("talk model %s on OpenAI: unreachable (%s)", self.model, type(exc).__name__)
            raise TalkError("the talk model could not be reached") from None
        except (openai.APIError, httpx.HTTPError) as exc:  # part-way through the answer
            log.warning("talk model %s on OpenAI broke off (%s)", self.model, type(exc).__name__)
            raise TalkError("the talk model broke off its answer") from None
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise TalkError("the talk model gave an answer Jarvis cannot read")
        message = choices[0].message
        calls: list[TalkCall] = []
        for call in getattr(message, "tool_calls", None) or []:
            function = getattr(call, "function", None)
            name = getattr(function, "name", None)
            if not isinstance(name, str) or not name:
                raise TalkError("the talk model gave an answer Jarvis cannot read")
            arguments = neutral.parse_arguments(getattr(function, "arguments", None))
            if not isinstance(arguments, dict):
                log.info("talk model %s gave arguments that are not a JSON object for %s", self.model, name)
                arguments = {}
            calls.append(TalkCall(name, arguments))
        usage = self._usage(response)
        return TalkReply(
            text=answer_text(getattr(message, "content", None)),
            calls=tuple(calls),
            finish=stop_reason(getattr(choices[0], "finish_reason", None), bool(calls)),
            usage=usage,
            cost_usd=estimate_cost(self.model, usage),
        )

    def _usage(self, response: Any) -> Usage:
        raw = getattr(response, "usage", None)
        if raw is None:
            log.warning("talk model %s on OpenAI answered without token usage", self.model)
            return Usage()
        cached = _count(getattr(getattr(raw, "prompt_tokens_details", None), "cached_tokens", None))
        prompt = _count(getattr(raw, "prompt_tokens", None))
        return Usage(
            input_tokens=max(0, prompt - cached),
            output_tokens=_count(getattr(raw, "completion_tokens", None)),
            cache_read_input_tokens=cached,
        )


def talk_model(model: str) -> OpenAITalkModel:
    return OpenAITalkModel(model)
