"""Qwen3.5-4B (4-bit, MLX) inside the brain process: one copy of the weights for two jobs.

- Chat, adapter off: the talk, summary, zoom (vision), worker and control roles, through the same role
  classes as a model server on this Mac (``local_chat``); only the call underneath differs. Thinking is
  off in the chat template. Tool calls come back in Qwen3.5's XML format and are parsed here.
- Decisions: the user's SelfJev-4B Vision LoRA scores answer candidates (``selfjev_mlx``). Without the
  adapter downloaded, the base model scores them alone (less accurate), so decisions work before it is.

The LoRA wraps the adapter's target linears of the language model with a layer whose switch is read on
every call: off, it adds nothing (no extra matmul); on, it adds ``scale * B(A(x))``. Switching is free.

One model per process, loaded at its first use, on one thread of its own: every MLX call (load, chat,
scoring) runs on that thread, one at a time, off the event loop. Nothing is downloaded here: the
weights must already be in the Hugging Face cache (the hub is switched to offline before it is
imported), so the engine never touches the network.

No prompt, answer or image is ever logged.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jarvis.claude_prices import Usage
from jarvis.live.local_voice.base import OnText, TalkError
from jarvis.providers import local_chat, neutral

log = logging.getLogger(__name__)

CHAT_MODEL = "qwen3.5-4b-selfjev"  # the chat roles' model id on the "local" provider
DECISION_MODEL = "selfjev-4b-vision"  # the decision model id
MODEL_IDS = (CHAT_MODEL, DECISION_MODEL)
BASE = ("mlx-community/Qwen3.5-4B-MLX-4bit", "32f3e8ecf65426fc3306969496342d504bfa13f3")  # repo, pinned revision
ADAPTER = ("Jwuthrich/selfjev-4b-vision", "96870c2253e64b7e5f2a4472ad49603643453cb2")
PACKAGE = "mlx_vlm"
PIP = "pip install 'jarvis[selfjev]'"
# ponytail: one pixel budget for chat and decisions (SelfJev trained at 1024 x 1024, one token per 32 x 32);
# a separate, larger one for zoom if small screen text reads badly.
MAX_PIXELS = 1024 * 1024
_REVISION = re.compile(r"[0-9a-f]{40}")
_TOOL_CALL = re.compile(r"<tool_call>(.*?)(?:</tool_call>|$)", re.DOTALL)


class EngineError(Exception):
    """The engine cannot run: ``reason`` is short and safe to show."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def hub_cache() -> Path:
    """The Hugging Face hub cache: HF_HUB_CACHE, else HF_HOME/hub, else ~/.cache/huggingface/hub."""
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"]).expanduser()
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]).expanduser() / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def snapshot(repo: str, revision: str) -> Path | None:
    """The cached snapshot folder of ``repo`` at ``revision``, or None when it is not on this Mac."""
    if _REVISION.fullmatch(revision) is None:
        raise ValueError(f"not a pinned revision: {revision!r}")
    folder = hub_cache() / ("models--" + repo.replace("/", "--")) / "snapshots" / revision
    return folder if (folder / "config.json").is_file() or (folder / "adapter_config.json").is_file() else None


def missing_weights() -> list[str]:
    """The repos that are not downloaded yet (empty when both are)."""
    return [repo for repo, revision in (BASE, ADAPTER) if snapshot(repo, revision) is None]


def download_sentence(repos: Sequence[str]) -> str:
    names = " and ".join(repos)
    return f"the weights of {names} are not on this Mac: download them once (hf download {' '.join(repos)})"


# --- the switchable LoRA ------------------------------------------------------------------------------------------


class Switch:
    """The adapter's state, shared by every LoRA layer of one model."""

    def __init__(self) -> None:
        self.on = False


def lora_layer(base: Any, a: Any, b: Any, scale: float, switch: Switch) -> Any:
    """``base`` (an MLX linear) wrapped: ``base(x) + scale * (x @ a.T) @ b.T`` while ``switch.on``.
    ``a`` is PEFT's lora_A (r x in), ``b`` its lora_B (out x r)."""
    import mlx.nn as nn

    class LoRALinear(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.base = base
            self.lora_a = a.T  # in x r
            self.lora_b = (b * scale).T  # r x out, the scale folded in
            self._switch = switch

        def __call__(self, x: Any) -> Any:
            y = self.base(x)
            if not self._switch.on:
                return y
            return y + ((x @ self.lora_a.astype(x.dtype)) @ self.lora_b.astype(x.dtype)).astype(y.dtype)

    return LoRALinear()


def attach_lora(language_model: Any, adapter: Path, switch: Switch) -> int:
    """Wrap every target linear of ``language_model`` with the PEFT adapter in ``adapter``; returns how many."""
    import mlx.core as mx

    config = json.loads((adapter / "adapter_config.json").read_text(encoding="utf-8"))
    scale = float(config["lora_alpha"]) / float(config["r"])
    weights = mx.load(str(adapter / "adapter_model.safetensors"))
    layers = language_model.model.layers
    count = 0
    for key, a in weights.items():
        if not key.endswith(".lora_A.weight"):
            continue
        path = key.removeprefix("base_model.model.model.").removesuffix(".lora_A.weight").split(".")
        # path: layers, N, self_attn | linear_attn, name
        if len(path) != 4 or path[0] != "layers":
            raise EngineError(f"the adapter has a weight Jarvis does not know: {key}")
        parent = getattr(layers[int(path[1])], path[2])
        b = weights[key.replace(".lora_A.", ".lora_B.")]
        setattr(parent, path[3], lora_layer(getattr(parent, path[3]), a.astype(mx.bfloat16), b.astype(mx.bfloat16), scale, switch))
        count += 1
    expected = {"q_proj", "k_proj", "v_proj", "o_proj", "in_proj_qkv", "in_proj_z", "in_proj_a", "in_proj_b", "out_proj"}
    if set(config["target_modules"]) - expected:
        raise EngineError("the adapter targets layers Jarvis does not know")
    return count


# --- chat: messages in, text and tool calls out -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChatResult:
    text: str  # as the model wrote it, tool-call blocks removed
    calls: tuple[tuple[str, dict[str, Any]], ...]  # (name, arguments)
    finish: str  # "stop" or "length"
    prompt_tokens: int
    output_tokens: int


def template_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """OpenAI Chat Completions messages -> what Qwen3.5's chat template reads, and the image data URLs in
    order. An image becomes {"type": "image"}; a tool call's JSON arguments become an object (the template
    writes one <parameter> per key). Only data URLs are accepted: the engine never fetches anything."""
    out: list[dict[str, Any]] = []
    images: list[str] = []
    for message in messages:
        message = dict(message)
        content = message.get("content")
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url", "")
                    if not isinstance(url, str) or not url.startswith("data:image/"):
                        raise ValueError("an image must be a data URL")
                    images.append(url)
                    parts.append({"type": "image"})
                elif isinstance(part, dict) and part.get("type") == "text":
                    parts.append({"type": "text", "text": part.get("text", "")})
            message["content"] = parts
        calls = message.get("tool_calls")
        if calls:
            fixed = []
            for call in calls:
                function = dict(call.get("function") or {})
                arguments = neutral.parse_arguments(function.get("arguments"))
                function["arguments"] = arguments if isinstance(arguments, dict) else {}
                fixed.append({**call, "function": function})
            message["tool_calls"] = fixed
        out.append(message)
    return out, images


def parse_output(text: str, tools: list[dict[str, Any]]) -> tuple[str, tuple[tuple[str, dict[str, Any]], ...]]:
    """The model's text without its <tool_call> blocks, and the calls those blocks hold. ValueError when a
    block cannot be read."""
    from mlx_lm.tool_parsers.qwen3_coder import parse_tool_call

    calls = []
    for block in _TOOL_CALL.findall(text):
        block = block.strip()
        if not block.endswith("</function>"):
            raise ValueError("an unfinished tool call")
        parsed = parse_tool_call(block, tools)
        calls.append((parsed["name"], parsed["arguments"]))
    return _TOOL_CALL.sub("", text).strip(), tuple(calls)


def _fork(cache: list[Any]) -> list[Any]:
    """A copy of a prompt cache that a continuation can extend without changing the original: KV caches
    write past the shared prefix only, the DeltaNet state lists are copied."""
    forked = []
    for entry in cache:
        twin = copy.copy(entry)
        if isinstance(getattr(twin, "cache", None), list):
            twin.cache = list(twin.cache)
        forked.append(twin)
    return forked


class Engine:
    """The model of this process. Every method that touches MLX runs on ``self._pool``'s one thread."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlx-model")
        self._model: Any = None
        self._processor: Any = None
        self._switch = Switch()
        self._system_cache = None
        self._yes_no: tuple[int, int] | None = None
        self.loaded_s: float | None = None
        self.has_adapter = False  # whether decisions run with the SelfJev LoRA (known once loaded)

    async def run(self, fn: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    # loading

    def problem(self) -> str | None:
        """Why the engine cannot load here, or None (checks the package and the base weights, loads nothing;
        the adapter is optional)."""
        import importlib.util

        if importlib.util.find_spec(PACKAGE) is None:
            return f"the mlx-vlm package is not installed: {PIP}"
        return download_sentence([BASE[0]]) if snapshot(*BASE) is None else None

    def load_sync(self) -> None:
        if self._model is not None:
            return
        problem = self.problem()
        if problem is not None:
            raise EngineError(problem)
        started = time.monotonic()
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        import mlx_vlm

        base = snapshot(*BASE)
        adapter = snapshot(*ADAPTER)
        assert base is not None
        try:
            model, processor = mlx_vlm.load(str(base))
            if adapter is not None:
                attach_lora(model.language_model, adapter, self._switch)
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError(f"the model in {base} could not be loaded ({type(exc).__name__})") from None
        model.eval()
        image_processor = getattr(processor, "image_processor", None)
        if image_processor is not None:
            image_processor.max_pixels = MAX_PIXELS
        tokenizer = processor.tokenizer
        ids = [tokenizer.encode(word, add_special_tokens=False) for word in ("yes", "no")]
        if any(len(i) != 1 for i in ids):
            raise EngineError("the tokenizer splits yes or no: the decision readout needs one token each")
        self._yes_no = (ids[0][0], ids[1][0])
        self._model, self._processor = model, processor
        self.has_adapter = adapter is not None
        self.loaded_s = time.monotonic() - started
        log.info("mlx model %s loaded in %.1f s (SelfJev adapter %s)", BASE[0], self.loaded_s, "attached" if adapter else "not downloaded")

    async def load(self) -> None:
        await self.run(self.load_sync)

    # chat (adapter off)

    def _cached_system(self, prompt: str) -> dict[str, Any]:
        """Fork one exact text-only system prefix. Never rewind a DeltaNet state or reuse a user turn."""
        if not prompt.startswith("<|im_start|>system\n") or "<|im_end|>" not in prompt:
            return {}
        prefix = prompt.partition("<|im_end|>")[0] + "<|im_end|>"
        ids = self._processor.tokenizer.encode(prefix, add_special_tokens=False)
        if not 512 <= len(ids) <= 8192:
            return {}
        import mlx.core as mx
        from mlx_vlm.generate.common import PromptCacheState

        if self._system_cache is None or self._system_cache[0] != ids:
            cache = self._model.language_model.make_cache()
            self._model(mx.array([ids]), cache=cache, skip_logits=True)
            mx.eval([entry.state for entry in cache])
            self._system_cache = ids, cache
        state = PromptCacheState()
        state.update(ids, _fork(self._system_cache[1]))
        return {"prompt_cache_state": state}

    def chat_sync(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int,
        on_token: Callable[[str], None] | None = None,
    ) -> ChatResult:
        from mlx_vlm import stream_generate
        from mlx_vlm.utils import load_image

        self.load_sync()
        templated, urls = template_messages(messages)
        prompt = self._processor.tokenizer.apply_chat_template(
            templated, tools=tools or None, add_generation_prompt=True, enable_thinking=False, tokenize=False,
        )
        images = [load_image(url) for url in urls]
        self._switch.on = False
        text, last = [], None
        reuse = self._cached_system(prompt) if tools and not images else {}
        for last in stream_generate(
            self._model, self._processor, prompt, image=images or None, max_tokens=max_tokens, temperature=0.0, **reuse,
        ):
            text.append(last.text)
            if on_token is not None:
                on_token(last.text)
        assert last is not None
        answer, calls = parse_output("".join(text), tools)
        finish = "length" if last.generation_tokens >= max_tokens and not calls else "stop"
        return ChatResult(answer, calls, finish, last.prompt_tokens, last.generation_tokens)

    # decisions (adapter on)

    def score_sync(
        self, root: str, images: Sequence[str], questions: Sequence[tuple[str, Sequence[str]]],
    ) -> list[list[float]]:
        """For each question (head, branches): z = logit(yes) - logit(no) after each branch, every branch
        continuing ``root`` + that head.

        ``root`` holds one ``<|vision_start|><|image_pad|><|vision_end|>`` per image of ``images`` (data
        URLs); root, head and each branch are tokenized apart, as SelfJev's tree engine does. The root runs
        once, each head once on a copy of the root's cache, each branch on a copy of its head's cache."""
        import mlx.core as mx
        from mlx_vlm.utils import load_image

        self.load_sync()
        assert self._yes_no is not None
        tokenizer = self._processor.tokenizer
        extra: dict[str, Any] = {}
        if images:
            inputs = self._processor(text=[root], images=[load_image(url) for url in images], return_tensors="np")
            root_ids = [int(i) for i in inputs["input_ids"][0]]
            extra = {"pixel_values": mx.array(inputs["pixel_values"]), "image_grid_thw": mx.array(inputs["image_grid_thw"])}
        else:
            root_ids = tokenizer.encode(root, add_special_tokens=False)
        yes, no = self._yes_no
        self._switch.on = self.has_adapter
        try:
            # only the last position's logits are ever read: skip the 248k-row projection of the others
            cache = self._model.language_model.make_cache()
            self._model(mx.array([root_ids]), cache=cache, skip_logits=True, **extra)
            mx.eval([c.state for c in cache])
            out: list[list[float]] = []
            for head, branches in questions:
                head_cache = _fork(cache)
                self._model.language_model(mx.array([tokenizer.encode(head, add_special_tokens=False)]), cache=head_cache, skip_logits=True)
                mx.eval([c.state for c in head_cache])
                scores = []
                for branch in branches:
                    ids = tokenizer.encode(branch, add_special_tokens=False)
                    logits = self._model.language_model(mx.array([ids]), cache=_fork(head_cache), logits_to_keep=1).logits[0, -1]
                    z = logits[yes].astype(mx.float32) - logits[no].astype(mx.float32)
                    scores.append(float(z.item()))
                out.append(scores)
            return out
        finally:
            self._switch.on = False


_engine: Engine | None = None


def engine() -> Engine:
    """The one engine of this process."""
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine


# --- the roles, on local_chat's classes ---------------------------------------------------------------------------


class _Stopped(Exception):
    """The caller of a chat was cancelled."""


class MlxChat:
    """Stands in for ``local_chat._LocalChat``: the same ``call``, answered by the engine (adapter off)."""

    def __init__(self, model: str, *, label: str, engine_: Engine | None = None) -> None:
        if model != CHAT_MODEL:
            raise ValueError(f"the in-process model is {CHAT_MODEL}, not {model!r}")
        self.model = model
        self._label = label
        self._engine = engine_ or engine()

    async def call(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int, on_text: OnText | None = None
    ) -> local_chat._Answer:
        loop = asyncio.get_running_loop()
        stopped = False

        def on_token(text: str) -> None:
            if stopped:
                raise _Stopped  # nobody waits for the rest, and the next call waits for this thread
            if on_text is not None:
                loop.call_soon_threadsafe(on_text, text)

        try:
            result: ChatResult = await self._engine.run(self._engine.chat_sync, messages, tools, max_tokens, on_token)
        except asyncio.CancelledError:
            stopped = True
            raise
        except EngineError as exc:
            raise local_chat._Failed(exc.reason) from None
        except ValueError:
            raise local_chat._Failed(local_chat.UNREADABLE, retryable=True) from None
        calls = tuple(local_chat._Call(None, name, arguments, neutral.parse_arguments(arguments)) for name, arguments in result.calls)
        return local_chat._Answer(
            text=local_chat.answer_text(result.text),
            calls=calls,
            stop_reason=local_chat.stop_reason(result.finish, bool(calls)),
            usage=Usage(input_tokens=result.prompt_tokens, output_tokens=result.output_tokens, cost_usd=0.0),
        )


# ponytail: the role classes below reuse local_chat's whole request and answer handling and only swap the
# chat underneath; their __init__ sets the same attributes as the parent's.


class MlxVision(local_chat.LocalVision):
    def __init__(self, model: str, *, on_usage: Callable[[str, Usage], None], engine_: Engine | None = None) -> None:
        self._chat = MlxChat(model, label="zoom", engine_=engine_)  # type: ignore[assignment]
        self.model = model
        self._on_usage = on_usage


class MlxWorkerModel(local_chat.LocalWorkerModel):
    def __init__(self, model: str, *, engine_: Engine | None = None) -> None:
        self._chat = MlxChat(model, label="worker", engine_=engine_)  # type: ignore[assignment]
        self.model = model
        self._minted = 0


class MlxSummaryModel(local_chat.LocalSummaryModel):
    def __init__(self, model: str, *, engine_: Engine | None = None) -> None:
        self._chat = MlxChat(model, label="summary", engine_=engine_)  # type: ignore[assignment]
        self.model = model


class MlxTalkModel(local_chat.LocalTalkModel):
    def __init__(self, model: str, *, engine_: Engine | None = None) -> None:
        self._chat = MlxChat(model, label="talk", engine_=engine_)  # type: ignore[assignment]
        self.server = None  # type: ignore[assignment]
        self.model = model

    async def check(self) -> None:
        """Loads the model (a few seconds the first time), so the first answer does not wait for it."""
        engine_ = self._chat._engine  # type: ignore[attr-defined]
        problem = engine_.problem()
        if problem is not None:
            raise TalkError(problem)
        try:
            await engine_.load()
        except EngineError as exc:
            raise TalkError(exc.reason) from None
