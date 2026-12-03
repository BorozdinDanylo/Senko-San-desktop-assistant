"""Queued input must see complete, persisted answers and finished tool turns."""
import asyncio
from collections.abc import AsyncIterator
import importlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from openai.types.responses import ResponseFunctionToolCall

from core.components import types as history_module
from core.components.mode import ModeState
from core.components.queues import Queues
from senko import NewMessage
from senko_protocol.enum import RuntimeMode


async def stream_text(text: str) -> AsyncIterator[Any]:
    yield SimpleNamespace(type="response.output_text.delta", delta=text)


class QueuedRequestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root: Path = Path(self.directory.name)
        prompt: Path = root / "prompt.md"
        prompt.write_text("Instructions")
        paths: Any = patch.multiple(
            history_module, HISTORY_DB_PATH=root / "history.db", SYSTEM_SENKO_PROMPT=prompt,
            MAIN_MEMORIES_PATH=root / "missing-main", NOTES_TO_NEXT_START_PATH=root / "missing-notes",
        )
        paths.start()
        self.addCleanup(paths.stop)
        self.history: history_module.History = history_module.History.__new__(history_module.History)
        self.history.summary_client = SimpleNamespace(close=AsyncMock())
        await self.history.load()
        self.addAsyncCleanup(self.history.close)
        size: Any = patch.object(self.history, "size", return_value=0)
        size.start()
        self.addCleanup(size.stop)
        state: Any = patch.multiple(
            ModeState, mode=RuntimeMode.ACTIVE, silent=False, requested=None,
            changed=asyncio.Event(), background_pending=0, publish=None, request_handler=None,
        )
        state.start()
        self.addCleanup(state.stop)
        self.text_queue: asyncio.Queue[str] = asyncio.Queue()
        self.tts_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        queues: Any = patch.multiple(Queues, text_analiz=self.text_queue, tts_queue=self.tts_queue)
        queues.start()
        self.addCleanup(queues.stop)
        self.tools: Any = SimpleNamespace(tools_shamas=[], execute=AsyncMock())
        with patch.dict("sys.modules", {"tools": SimpleNamespace(Tool=self.tools)}):
            self.module: Any = importlib.import_module("senko.models.speaker")
        tools: Any = patch.object(self.module, "Tool", self.tools)
        tools.start()
        self.addCleanup(tools.stop)
        self.speaker: Any = self.module.Speaker.__new__(self.module.Speaker)
        self.speaker.history = self.history
        NewMessage.clear()
        self.addCleanup(NewMessage.clear)

    async def test_input_queued_during_generation_sees_complete_answer_without_playback(self) -> None:
        started: asyncio.Event = asyncio.Event()
        finish: asyncio.Event = asyncio.Event()
        inputs: list[list[dict[str, Any]]] = []
        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_text.delta", delta="Перша ")
            started.set()
            await finish.wait()
            yield SimpleNamespace(type="response.output_text.delta", delta="відповідь.")
        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            return first() if len(inputs) == 1 else stream_text("Друга відповідь.")
        self.speaker.client = SimpleNamespace(responses=SimpleNamespace(create=create))
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
        try:
            await self.text_queue.put("Перше питання")
            await asyncio.wait_for(started.wait(), 1)
            await self.text_queue.put("Друге питання")
            finish.set()
            await asyncio.wait_for(self.text_queue.join(), 1)
            self.assertEqual(len(inputs), 2)
            self.assertEqual(inputs[1][-3:], [
                {"role": "user", "content": "Перше питання"},
                {"role": "assistant", "content": "Перша відповідь."},
                {"role": "user", "content": "Друге питання"},
            ])
            # Nothing consumed the speech queue: persistence must not wait for TTS.
            self.assertEqual(self.tts_queue.qsize(), 2)
            reloaded: history_module.History = history_module.History.__new__(history_module.History)
            reloaded.summary_client = SimpleNamespace(close=AsyncMock())
            try:
                await reloaded.load()
                self.assertEqual(reloaded.get(), self.history.get())
            finally:
                await reloaded.close()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_cancellation_of_later_tool_keeps_earlier_result(self) -> None:
        second_tool: asyncio.Event = asyncio.Event()
        first_call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call", call_id="first", name="terminal_command", arguments="{}",
        )
        last_call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call", call_id="last", name="terminal_command", arguments="{}",
        )
        async def stream() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_item.done", item=first_call)
            yield SimpleNamespace(type="response.output_item.done", item=last_call)
        async def execute(call: ResponseFunctionToolCall) -> dict[str, str]:
            if call.call_id == "last":
                second_tool.set()
                await asyncio.Event().wait()
            return {"type": "function_call_output", "call_id": call.call_id, "output": "verified result"}
        self.tools.execute.side_effect = execute
        self.speaker.client = SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(return_value=stream())))
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
        try:
            await self.text_queue.put("Перевір дві справи")
            await asyncio.wait_for(second_tool.wait(), 1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.wait_for(self.text_queue.join(), 1)
            outputs: list[dict[str, Any]] = [item for item in self.history.get() if item.get("type") == "function_call_output"]
            self.assertEqual(len(outputs), 2)
            self.assertEqual(outputs[0], {"type": "function_call_output", "call_id": "first", "output": "verified result"})
            self.assertEqual(outputs[1]["call_id"], "last")
            self.assertIn("interrupted", outputs[1]["output"])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_queued_user_cannot_overtake_tool_continuation(self) -> None:
        executing: asyncio.Event = asyncio.Event()
        finish_tool: asyncio.Event = asyncio.Event()
        inputs: list[list[dict[str, Any]]] = []
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call", call_id="check", name="terminal_command", arguments="{}",
        )
        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_text.delta", delta="Перевіряю.")
            yield SimpleNamespace(type="response.output_item.done", item=call)
        async def execute(tool_call: ResponseFunctionToolCall) -> dict[str, str]:
            executing.set()
            await finish_tool.wait()
            return {"type": "function_call_output", "call_id": tool_call.call_id, "output": "verified"}
        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            match len(inputs):
                case 1:
                    return first()
                case 2:
                    return stream_text("Перевірку завершено.")
                case 3:
                    return stream_text("Відповідь на друге питання.")
                case _:
                    raise AssertionError("Unexpected extra LLM invocation")
        self.tools.execute.side_effect = execute
        self.speaker.client = SimpleNamespace(responses=SimpleNamespace(create=create))
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
        try:
            await self.text_queue.put("Перевір")
            await asyncio.wait_for(executing.wait(), 1)
            await self.text_queue.put("Друге питання")
            finish_tool.set()
            await asyncio.wait_for(self.text_queue.join(), 1)
            self.assertEqual(len(inputs), 3)
            self.assertNotIn({"role": "user", "content": "Друге питання"}, inputs[1])
            self.assertEqual([item.get("type", item.get("role")) for item in inputs[1][-3:]], [
                "assistant", "function_call", "function_call_output",
            ])
            self.assertEqual(inputs[2][-2:], [
                {"role": "assistant", "content": "Перевірку завершено."},
                {"role": "user", "content": "Друге питання"},
            ])
            self.tools.execute.assert_awaited_once()
            self.assertFalse(task.done())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
