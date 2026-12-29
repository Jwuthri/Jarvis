"""The in-process Qwen3.5-4B (mlx_model): the roles on a fake engine, message and answer translation, the
switchable LoRA layer and the download check. No model is loaded."""

import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from jarvis.live.local_voice.base import TalkError
from jarvis.providers import local_chat, mlx_model
from jarvis.providers.mlx_model import CHAT_MODEL, ChatResult, EngineError
from jarvis.tools.look import VisionError
from jarvis.worker.agent import WorkerModelError

PNG = "data:image/png;base64,iVBORw0KGgo="
TOOL = {"name": "list_dir", "description": "List a folder", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}


class FakeEngine:
    """Records each chat and answers with the next result (or raises it)."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.seen: list[tuple[Any, ...]] = []
        self.loaded = 0
        self.problem_text: str | None = None

    async def run(self, fn: Any, *args: Any) -> Any:
        return fn(*args)

    def chat_sync(self, messages: Any, tools: Any, max_tokens: int, on_token: Any = None) -> ChatResult:
        self.seen.append((messages, tools, max_tokens))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def problem(self) -> str | None:
        return self.problem_text

    async def load(self) -> None:
        self.loaded += 1


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class RolesTest(unittest.TestCase):
    def test_talk_reply_carries_text_calls_and_usage(self) -> None:
        engine = FakeEngine(ChatResult("<think>x</think>On it.", (("run_task", {"task": "sum up"}),), "stop", 120, 9))
        talk = mlx_model.MlxTalkModel(CHAT_MODEL, engine_=engine)  # type: ignore[arg-type]
        reply = run(talk.reply([{"role": "user", "content": "hi"}], [{"type": "function", "function": {"name": "run_task"}}]))
        self.assertEqual((reply.text, reply.finish, reply.cost_usd), ("On it.", "tool_use", 0.0))
        self.assertEqual([(c.name, c.args) for c in reply.calls], [("run_task", {"task": "sum up"})])
        self.assertEqual((reply.usage.input_tokens, reply.usage.output_tokens), (120, 9))
        self.assertEqual(engine.seen[0][2], local_chat.TALK_MAX_TOKENS)
        self.assertEqual((talk.provider, talk.model), ("local", CHAT_MODEL))

    def test_talk_check_loads_or_names_the_problem(self) -> None:
        engine = FakeEngine()
        talk = mlx_model.MlxTalkModel(CHAT_MODEL, engine_=engine)  # type: ignore[arg-type]
        run(talk.check())
        self.assertEqual(engine.loaded, 1)
        engine.problem_text = "the mlx-vlm package is not installed: pip install 'jarvis[selfjev]'"
        with self.assertRaises(TalkError) as raised:
            run(talk.check())
        self.assertEqual(str(raised.exception), engine.problem_text)

    def test_an_engine_error_becomes_the_roles_error(self) -> None:
        engine = FakeEngine(EngineError("the weights are not on this Mac"), ValueError("bad tool call"))
        talk = mlx_model.MlxTalkModel(CHAT_MODEL, engine_=engine)  # type: ignore[arg-type]
        with self.assertRaises(TalkError) as raised:
            run(talk.reply([{"role": "user", "content": "hi"}], []))
        self.assertEqual(str(raised.exception), "the weights are not on this Mac")
        worker = mlx_model.MlxWorkerModel(CHAT_MODEL, engine_=engine)  # type: ignore[arg-type]
        with self.assertRaises(WorkerModelError) as werr:
            run(worker.turn([], [{"role": "user", "content": "go"}], []))
        self.assertTrue(werr.exception.retryable)

    def test_vision_sends_the_image_and_counts_usage(self) -> None:
        engine = FakeEngine(ChatResult("The total is $900.", (), "stop", 900, 7), ChatResult("", (), "stop", 900, 0))
        usages: list[Any] = []
        vision = mlx_model.MlxVision(CHAT_MODEL, on_usage=lambda m, u: usages.append((m, u)), engine_=engine)  # type: ignore[arg-type]
        self.assertEqual(run(vision.describe(b"\x89PNG", "image/png", "Total?")), "The total is $900.")
        user = engine.seen[0][0][1]["content"]
        self.assertEqual(user[0]["image_url"]["url"][:22], "data:image/png;base64,")
        self.assertEqual(usages[0][0], CHAT_MODEL)
        with self.assertRaises(VisionError):
            run(vision.describe(b"\x89PNG", "image/png", "Total?"))

    def test_worker_turns_round_trip(self) -> None:
        engine = FakeEngine(ChatResult("", (("list_dir", {"path": "~/Downloads"}),), "stop", 50, 12), ChatResult("Two files.", (), "stop", 80, 4))
        worker = mlx_model.MlxWorkerModel(CHAT_MODEL, engine_=engine)  # type: ignore[arg-type]
        system = [{"type": "text", "text": "Do file jobs."}]
        first = run(worker.turn(system, [{"role": "user", "content": "What is in Downloads?"}], [TOOL]))
        self.assertEqual([(u.id, u.name, u.input) for u in first.tool_uses], [("call-1", "list_dir", {"path": "~/Downloads"})])
        self.assertEqual(first.stop_reason, "tool_use")
        self.assertEqual(engine.seen[0][1][0]["function"]["name"], "list_dir")
        history = [
            {"role": "user", "content": "What is in Downloads?"},
            {"role": "assistant", "content": first.content},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-1", "content": "a.pdf\nb.jpg"}]},
        ]
        second = run(worker.turn(system, history, [TOOL]))
        self.assertEqual((second.texts, second.stop_reason), (["Two files."], "end_turn"))
        sent = engine.seen[1][0]
        self.assertEqual([m["role"] for m in sent], ["system", "user", "assistant", "tool"])
        self.assertEqual(json.loads(sent[2]["tool_calls"][0]["function"]["arguments"]), {"path": "~/Downloads"})

    def test_only_the_in_process_model_id(self) -> None:
        with self.assertRaises(ValueError):
            mlx_model.MlxSummaryModel("qwen3:4b", engine_=FakeEngine())  # type: ignore[arg-type]


class TranslationTest(unittest.TestCase):
    def test_template_messages(self) -> None:
        messages = [
            {"role": "user", "content": [{"type": "text", "text": "Look:"}, {"type": "image_url", "image_url": {"url": PNG}}]},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c", "type": "function", "function": {"name": "f", "arguments": '{"a": 1, "b": null}'}}]},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "d", "type": "function", "function": {"name": "g", "arguments": "not json"}}]},
        ]
        out, images = mlx_model.template_messages(messages)
        self.assertEqual(out[0]["content"], [{"type": "text", "text": "Look:"}, {"type": "image"}])
        self.assertEqual(images, [PNG])
        self.assertEqual(out[1]["tool_calls"][0]["function"]["arguments"], {"a": 1})
        self.assertEqual(out[2]["tool_calls"][0]["function"]["arguments"], {})
        self.assertIsInstance(messages[1]["tool_calls"][0]["function"]["arguments"], str)  # the input is untouched
        with self.assertRaises(ValueError):
            mlx_model.template_messages([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://x/y.png"}}]}])

    @unittest.skipIf(importlib.util.find_spec("mlx_lm") is None, "mlx-lm is not installed")
    def test_parse_output(self) -> None:
        tools = [{"type": "function", "function": {"name": "run_task", "parameters": {"type": "object", "properties": {"n": {"type": "integer"}}}}}]
        text = "Sure.\n\n<tool_call>\n<function=run_task>\n<parameter=n>\n3\n</parameter>\n</function>\n</tool_call>"
        self.assertEqual(mlx_model.parse_output(text, tools), ("Sure.", (("run_task", {"n": 3}),)))
        self.assertEqual(mlx_model.parse_output("Just text.", []), ("Just text.", ()))
        with self.assertRaises(ValueError):
            mlx_model.parse_output("<tool_call>\n<function=run_task>\n<parameter=n>\n3", tools)


class EngineTest(unittest.TestCase):
    @unittest.skipIf(importlib.util.find_spec("mlx_vlm") is None, "mlx-vlm is not installed")
    def test_cached_system_forks_only_an_exact_system_prefix(self) -> None:
        import mlx.core as mx

        engine = mlx_model.Engine()
        engine._processor = mock.Mock()
        encode = engine._processor.tokenizer.encode
        encode.side_effect = lambda text, **kw: list(text.encode())
        engine._model = mock.Mock()
        engine._model.language_model.make_cache.side_effect = lambda: [mock.Mock(state=mx.array([0]), cache=[1])]
        self.assertEqual(engine._cached_system("user only"), {})
        self.assertEqual(engine._cached_system("<|im_start|>system\nshort<|im_end|>"), {})
        prefix = "<|im_start|>system\n" + "a" * 520 + "<|im_end|>"
        first = engine._cached_system(prefix + "first question")["prompt_cache_state"]
        first.cache[0].cache[0] = 2
        second = engine._cached_system(prefix + "second question")["prompt_cache_state"]
        self.assertEqual(second.cache[0].cache, [1])
        self.assertEqual(second.token_ids, list(prefix.encode()))
        engine._model.assert_called_once()
        engine._cached_system(prefix.replace("aaa", "bbb"))
        self.assertEqual(engine._model.call_count, 2)

    @unittest.skipIf(importlib.util.find_spec("mlx") is None, "mlx is not installed")
    def test_lora_layer_switches(self) -> None:
        import mlx.core as mx
        import mlx.nn as nn

        base = nn.Linear(4, 3, bias=False)
        a, b = mx.ones((2, 4)), mx.ones((3, 2))
        switch = mlx_model.Switch()
        layer = mlx_model.lora_layer(base, a, b, 2.0, switch)
        x = mx.array([[1.0, 0.0, 0.0, 1.0]])
        self.assertTrue(mx.array_equal(layer(x), base(x)).item())
        switch.on = True
        self.assertTrue(mx.allclose(layer(x), base(x) + 2.0 * (x @ a.T) @ b.T).item())  # + 2 * 2 * 2 = 8 per output

    def test_downloads_are_checked_without_the_network(self) -> None:
        with tempfile.TemporaryDirectory() as cache, mock.patch.dict(os.environ, {"HF_HUB_CACHE": cache}):
            self.assertEqual(mlx_model.missing_weights(), [mlx_model.BASE[0], mlx_model.ADAPTER[0]])
            with mock.patch.object(importlib.util, "find_spec", return_value=object()):
                self.assertEqual(
                    mlx_model.Engine().problem(),
                    "the weights of mlx-community/Qwen3.5-4B-MLX-4bit are not on this Mac: download them once "
                    "(hf download mlx-community/Qwen3.5-4B-MLX-4bit)",
                )
                for (repo, revision), name in ((mlx_model.BASE, "config.json"), (mlx_model.ADAPTER, "adapter_config.json")):
                    folder = Path(cache) / ("models--" + repo.replace("/", "--")) / "snapshots" / revision
                    folder.mkdir(parents=True)
                    (folder / name).write_text("{}")
                    self.assertIsNone(mlx_model.Engine().problem())  # the base is enough: the adapter is optional
            self.assertEqual(mlx_model.missing_weights(), [])
            with mock.patch.object(importlib.util, "find_spec", return_value=None):
                self.assertEqual(mlx_model.Engine().problem(), "the mlx-vlm package is not installed: pip install 'jarvis[selfjev]'")
        with self.assertRaises(ValueError):
            mlx_model.snapshot("a/b", "main")

    def test_fork_copies_state_lists_only(self) -> None:
        class Arrays:
            def __init__(self) -> None:
                self.cache = [1, 2]

        class KV:
            offset = 5

        arrays, kv = Arrays(), KV()
        forked = mlx_model._fork([arrays, kv])
        forked[0].cache[0] = 9
        forked[1].offset = 7
        self.assertEqual((arrays.cache, kv.offset), ([1, 2], 5))


if __name__ == "__main__":
    unittest.main()
