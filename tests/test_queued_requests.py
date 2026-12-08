"""Persist replies and let new input revise the next tool-continuation round."""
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

    async def test_hosted_web_search_answers_without_local_tool_execution(self) -> None:
        async def stream() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_item.done",
                item=SimpleNamespace(type="web_search_call", id="search", status="completed"),
            )
            yield SimpleNamespace(type="response.output_text.delta", delta="Знайшла актуальні дані.")

        create: AsyncMock = AsyncMock(return_value=stream())
        self.speaker.client = SimpleNamespace(responses=SimpleNamespace(create=create))
        function_tool: dict[str, str] = {"type": "function", "name": "existing_tool"}
        self.tools.tools_shamas = [function_tool]

        await self.speaker.respond()

        self.assertEqual(create.await_count, 1)
        self.assertEqual(create.call_args.kwargs["tools"], [function_tool, {"type": "web_search"}])
        self.assertEqual(self.tools.tools_shamas, [function_tool])
        self.tools.execute.assert_not_awaited()
        self.assertEqual(self.history.get()[-1]["content"], "Знайшла актуальні дані.")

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

    async def test_three_second_recording_interrupts_old_id_but_accepts_the_updated_reply(self) -> None:
        import numpy as np
        from audio.input import Microphone, SAMPLE_RATE
        from audio.output import Player
        from senko_client.components import Events as DesktopEvents, Queues as DesktopQueues
        from senko_protocol.event import AsyncEvent

        executing: asyncio.Event = asyncio.Event()
        finish_tool: asyncio.Event = asyncio.Event()
        interrupted: asyncio.Event = asyncio.Event()
        response_ids: list[str] = []
        playback: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call", call_id="check", name="terminal_command", arguments="{}",
        )
        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_text.delta", delta="Стара відповідь.")
            yield SimpleNamespace(type="response.output_item.done", item=call)
        async def create(**kwargs: Any) -> Any:
            return first() if len(response_ids) == 1 else stream_text("Відповідь з урахуванням уточнення.")
        async def execute(tool_call: ResponseFunctionToolCall) -> dict[str, str]:
            executing.set()
            await finish_tool.wait()
            return {"type": "function_call_output", "call_id": tool_call.call_id, "output": "verified"}
        async def announce(response_id: str) -> None:
            response_ids.append(response_id)
            player.response_started(response_id)
        async def interrupt() -> None:
            await player.interrupt()
            interrupted.set()
        event: AsyncEvent[[]] = AsyncEvent()
        event.subscribe(interrupt)
        self.tools.execute.side_effect = execute
        self.speaker.client = SimpleNamespace(responses=SimpleNamespace(create=create))
        with patch.object(self.module.Events.on_response_started, "emit", side_effect=announce), patch.object(
            DesktopEvents, "on_interrupt", event,
        ), patch.object(DesktopQueues, "audio_queue", playback), patch("audio.output.sd.stop"), patch.object(
            Microphone, "singleton", None,
        ):
            microphone: Microphone = Microphone()
            task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
            try:
                await self.text_queue.put("Початкове прохання")
                await asyncio.wait_for(executing.wait(), 1)
                microphone._status = True
                microphone.push_to_talk = True
                microphone.sound_buffer_control(np.ones((SAMPLE_RATE * 3, 1), dtype=np.float32))
                await asyncio.wait_for(interrupted.wait(), 1)
                self.assertIn(response_ids[0], player.interrupted_ids)
                microphone._status = False
                microphone.push_to_talk = False
                microphone.clear_recording()
                await self.text_queue.put("Уточнення після запису")
                finish_tool.set()
                await asyncio.wait_for(self.text_queue.join(), 1)
                self.assertEqual(len(response_ids), 2)
                self.assertNotEqual(response_ids[0], response_ids[1])
                self.assertNotIn(response_ids[1], player.interrupted_ids)
                old_chunk: tuple[str, str] = self.tts_queue.get_nowait()
                new_chunk: tuple[str, str] = self.tts_queue.get_nowait()
                self.assertEqual(old_chunk[0], response_ids[0])
                self.assertEqual(new_chunk[0], response_ids[1])
                player.receive_audio(old_chunk[0], b"late old synthesis")
                player.receive_audio(new_chunk[0], b"new reply")
                self.assertEqual(playback.get_nowait(), (response_ids[1], b"new reply"))
                self.assertTrue(playback.empty())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_new_user_input_prevents_a_stale_tool_requested_mode_change(self) -> None:
        target: RuntimeMode
        for target in (RuntimeMode.SILENT, RuntimeMode.SLEEP):
            with self.subTest(target=target):
                executing: asyncio.Event = asyncio.Event()
                finish_tool: asyncio.Event = asyncio.Event()
                inputs: list[list[dict[str, Any]]] = []
                call: ResponseFunctionToolCall = ResponseFunctionToolCall(
                    type="function_call", call_id="mode", name="runtime_set_mode", arguments="{}",
                )
                async def first() -> AsyncIterator[Any]:
                    yield SimpleNamespace(type="response.output_item.done", item=call)
                async def execute(tool_call: ResponseFunctionToolCall) -> dict[str, str]:
                    ModeState.requested = target
                    executing.set()
                    await finish_tool.wait()
                    return {"type": "function_call_output", "call_id": tool_call.call_id, "output": "mode requested"}
                async def create(**kwargs: Any) -> Any:
                    inputs.append(kwargs["input"])
                    return first() if len(inputs) == 1 else stream_text("Залишаюся для уточнення.")
                self.tools.execute.side_effect = execute
                self.speaker.client = SimpleNamespace(responses=SimpleNamespace(create=create))
                task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
                try:
                    await self.text_queue.put("Виконай завдання")
                    await asyncio.wait_for(executing.wait(), 1)
                    await self.text_queue.put("Зачекай, є уточнення")
                    finish_tool.set()
                    await asyncio.wait_for(self.text_queue.join(), 1)
                    self.assertEqual(len(inputs), 2)
                    self.assertEqual(inputs[1][-1], {"role": "user", "content": "Зачекай, є уточнення"})
                    self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                    self.assertIsNone(ModeState.requested)
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_queued_updates_join_tool_results_before_the_next_llm_call(self) -> None:
        executing: asyncio.Event = asyncio.Event()
        finish_tool: asyncio.Event = asyncio.Event()
        answering: asyncio.Event = asyncio.Event()
        finish_answer: asyncio.Event = asyncio.Event()
        inputs: list[list[dict[str, Any]]] = []
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call", call_id="check", name="terminal_command", arguments="{}",
        )
        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_text.delta", delta="Перевіряю.")
            yield SimpleNamespace(type="response.output_item.done", item=call)
        async def answer() -> AsyncIterator[Any]:
            answering.set()
            await finish_answer.wait()
            yield SimpleNamespace(type="response.output_text.delta", delta="Врахувала уточнення, зупиняю подальші дії.")
        async def execute(tool_call: ResponseFunctionToolCall) -> dict[str, str]:
            executing.set()
            await finish_tool.wait()
            return {"type": "function_call_output", "call_id": tool_call.call_id, "output": "verified"}
        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            if len(inputs) == 1:
                return first()
            if len(inputs) == 2:
                return answer()
            raise AssertionError("Queued updates must not cause separate duplicate replies")
        self.tools.execute.side_effect = execute
        self.speaker.client = SimpleNamespace(responses=SimpleNamespace(create=create))
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
        joined: asyncio.Task[None] | None = None
        try:
            await self.text_queue.put("Перевір")
            await asyncio.wait_for(executing.wait(), 1)
            await self.text_queue.put("Не продовжуй, я помилився")
            await self.text_queue.put("Ось уточнення")
            self.assertEqual(len(inputs), 1)
            finish_tool.set()
            await asyncio.wait_for(answering.wait(), 1)
            self.assertEqual(len(inputs), 2)
            self.assertEqual([item.get("type", item.get("role")) for item in inputs[1][-5:]], [
                "assistant", "function_call", "function_call_output", "user", "user",
            ])
            self.assertEqual(inputs[1][-2:], [
                {"role": "user", "content": "Не продовжуй, я помилився"},
                {"role": "user", "content": "Ось уточнення"},
            ])
            self.assertTrue(self.text_queue.empty())
            joined = asyncio.create_task(self.text_queue.join())
            await asyncio.sleep(.01)
            self.assertFalse(joined.done())
            finish_answer.set()
            await asyncio.wait_for(joined, 1)
            self.assertEqual(self.history.get()[-1]["content"], "Врахувала уточнення, зупиняю подальші дії.")
            self.tools.execute.assert_awaited_once()
            self.assertFalse(task.done())
        finally:
            task.cancel()
            if joined is not None:
                joined.cancel()
                await asyncio.gather(joined, return_exceptions=True)
            await asyncio.gather(task, return_exceptions=True)
