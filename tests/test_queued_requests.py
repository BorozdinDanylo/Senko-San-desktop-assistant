# Перевіряємо порядок реплік і результатів інструментів, коли надходять
# нові запити.

"""Persist replies and accept queued input at safe tool boundaries."""

import asyncio
import os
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
        self.directory: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.addCleanup(self.directory.cleanup)
        self.enterContext(
            patch.dict(
                os.environ, SENKO_USAGE_DB=self.directory.name + "/usage.db"
            )
        )
        root: Path = Path(self.directory.name)
        prompt: Path = root / "prompt.md"
        prompt.write_text("Instructions")
        paths: Any = patch.multiple(
            history_module,
            HISTORY_DB_PATH=root / "history.db",
            SYSTEM_SENKO_PROMPT=prompt,
            MAIN_MEMORIES_PATH=root / "missing-main",
            NOTES_TO_NEXT_START_PATH=root / "missing-notes",
        )
        paths.start()
        self.addCleanup(paths.stop)
        self.history: history_module.History = history_module.History.__new__(
            history_module.History
        )
        self.history.summary_client = SimpleNamespace(close=AsyncMock())

        await self.history.load()
        self.addAsyncCleanup(self.history.close)
        size: Any = patch.object(self.history, "size", return_value=0)
        size.start()
        self.addCleanup(size.stop)
        state: Any = patch.multiple(
            ModeState,
            mode=RuntimeMode.ACTIVE,
            silent=False,
            requested=None,
            changed=asyncio.Event(),
            background_pending=0,
            input_generation=0,
            publish=None,
            request_handler=None,
        )
        state.start()
        self.addCleanup(state.stop)
        self.text_queue: asyncio.Queue[str] = asyncio.Queue()
        self.tts_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        queues: Any = patch.multiple(
            Queues, text_analiz=self.text_queue, tts_queue=self.tts_queue
        )
        queues.start()
        self.addCleanup(queues.stop)
        self.tools: Any = SimpleNamespace(tools_shamas=[], execute=AsyncMock())

        with patch.dict(
            "sys.modules", {"tools": SimpleNamespace(Tool=self.tools)}
        ):
            self.module: Any = importlib.import_module("senko.models.speaker")
        tools: Any = patch.object(self.module, "Tool", self.tools)
        tools.start()
        self.addCleanup(tools.stop)
        self.speaker: Any = self.module.Speaker.__new__(self.module.Speaker)
        self.speaker.vision_outputs: dict[str, Any] = {}
        self.speaker.memory = SimpleNamespace(
            context="", retrieve=AsyncMock(), watch=asyncio.Event().wait
        )
        self.speaker.history = self.history
        NewMessage.clear()
        self.addCleanup(NewMessage.clear)

    async def test_natural_pause_starts_speech_before_stream_finishes(
        self,
    ) -> None:
        first: str = "У м. Київ о 12:45 було 23,5 градуса і 3.14 км до наступної станції міської електрички, "
        rest: str = "тому рухаємося далі."
        release: asyncio.Event = asyncio.Event()

        async def deltas() -> AsyncIterator[Any]:
            for character in first:
                yield SimpleNamespace(
                    type="response.output_text.delta", delta=character
                )
            await release.wait()
            yield SimpleNamespace(
                type="response.output_text.delta", delta=rest
            )

        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=AsyncMock(return_value=deltas()))
        )
        task: asyncio.Task[bool] = asyncio.create_task(
            self.speaker.generate_response()
        )

        try:
            response: str
            text: str
            response, text = await asyncio.wait_for(self.tts_queue.get(), 2)
            self.assertEqual(text, first)
            self.assertFalse(task.done())
            release.set()
            await task
            self.assertEqual(self.tts_queue.get_nowait(), (response, rest))
            self.assertEqual(self.history.get()[-1]["content"], first + rest)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_screenshot_is_sent_once_and_never_stored_in_database(
        self,
    ) -> None:
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="vision",
            name="vision_screenshot",
            arguments="{}",
        )
        image: list[dict[str, str]] = [
            {
                "type": "input_image",
                "image_url": "data:image/png;base64,c2NyZWVu",
            }
        ]

        async def capture_stream() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_item.done", item=call)
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        create: AsyncMock = AsyncMock(
            side_effect=[capture_stream(), stream_text("I see the desktop.")]
        )
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        self.tools.execute.return_value = {
            "type": "function_call_output",
            "call_id": "vision",
            "output": image,
        }

        await self.speaker.respond()
        self.assertEqual(
            create.call_args_list[1].kwargs["input"][-1]["output"], image
        )
        self.assertEqual(self.speaker.vision_outputs, {})
        self.assertNotIn("data:image", str(self.history.get()))
        assert self.history._db is not None

        async with self.history._db.execute(
            "SELECT data FROM messages"
        ) as cursor:
            rows: Any = await cursor.fetchall()
        self.assertNotIn("data:image", str(rows))

    async def test_hosted_web_search_answers_without_local_tool_execution(
        self,
    ) -> None:
        async def stream() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_item.done",
                item=SimpleNamespace(
                    type="web_search_call", id="search", status="completed"
                ),
            )
            yield SimpleNamespace(
                type="response.output_text.delta",
                delta="Знайшла актуальні дані.",
            )

        create: AsyncMock = AsyncMock(return_value=stream())
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        function_tool: dict[str, str] = {
            "type": "function",
            "name": "existing_tool",
        }
        self.tools.tools_shamas = [function_tool]

        await self.speaker.respond()

        self.assertEqual(create.await_count, 1)
        self.assertEqual(
            create.call_args.kwargs["tools"],
            [function_tool, {"type": "web_search"}],
        )
        self.assertEqual(self.tools.tools_shamas, [function_tool])
        self.tools.execute.assert_not_awaited()
        self.assertEqual(
            self.history.get()[-1]["content"], "Знайшла актуальні дані."
        )

    async def test_input_queued_during_generation_sees_complete_answer_without_playback(
        self,
    ) -> None:
        started: asyncio.Event = asyncio.Event()
        finish: asyncio.Event = asyncio.Event()
        inputs: list[list[dict[str, Any]]] = []

        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_text.delta", delta="Перша "
            )
            started.set()
            await finish.wait()
            yield SimpleNamespace(
                type="response.output_text.delta", delta="відповідь."
            )

        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            return (
                first()
                if len(inputs) == 1
                else stream_text("Друга відповідь.")
            )

        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())

        try:
            await self.text_queue.put("Перше питання")
            await asyncio.wait_for(started.wait(), 1)
            await self.text_queue.put("Друге питання")
            finish.set()
            await asyncio.wait_for(self.text_queue.join(), 1)
            self.assertEqual(len(inputs), 2)
            self.assertEqual(
                inputs[1][-3:],
                [
                    {"role": "user", "content": "Перше питання"},
                    {"role": "assistant", "content": "Перша відповідь."},
                    {"role": "user", "content": "Друге питання"},
                ],
            )
            # Чергу мовлення ніхто не читає. Запис історії має
            # завершитися без очікування синтезу.
            self.assertEqual(self.tts_queue.qsize(), 2)
            reloaded: history_module.History = history_module.History.__new__(
                history_module.History
            )
            reloaded.summary_client = SimpleNamespace(close=AsyncMock())

            try:
                await reloaded.load()
                self.assertEqual(reloaded.get(), self.history.get())
            finally:
                await reloaded.close()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_cancellation_of_later_tool_keeps_earlier_result(
        self,
    ) -> None:
        second_tool: asyncio.Event = asyncio.Event()
        first_call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="first",
            name="terminal_command",
            arguments="{}",
        )
        last_call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="last",
            name="terminal_command",
            arguments="{}",
        )

        async def stream() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_item.done", item=first_call
            )
            yield SimpleNamespace(
                type="response.output_item.done", item=last_call
            )
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        async def execute(call: ResponseFunctionToolCall) -> dict[str, str]:
            if call.call_id == "last":
                second_tool.set()
                await asyncio.Event().wait()
            return {
                "type": "function_call_output",
                "call_id": call.call_id,
                "output": "verified result",
            }

        self.tools.execute.side_effect = execute
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=AsyncMock(return_value=stream()))
        )
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())

        try:
            await self.text_queue.put("Перевір дві справи")
            await asyncio.wait_for(second_tool.wait(), 1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.wait_for(self.text_queue.join(), 1)
            outputs: list[dict[str, Any]] = [
                item
                for item in self.history.get()
                if item.get("type") == "function_call_output"
            ]
            self.assertEqual(len(outputs), 2)
            self.assertEqual(
                outputs[0],
                {
                    "type": "function_call_output",
                    "call_id": "first",
                    "output": "verified result",
                },
            )
            self.assertEqual(outputs[1]["call_id"], "last")
            self.assertIn("interrupted", outputs[1]["output"])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_three_second_recording_interrupts_old_id_but_accepts_the_updated_reply(
        self,
    ) -> None:
        import numpy as np
        from audio.input import Microphone, SAMPLE_RATE
        from audio.output import Player
        from senko_client.components import (
            Events as DesktopEvents,
            Queues as DesktopQueues,
        )
        from senko_protocol.event import AsyncEvent

        executing: asyncio.Event = asyncio.Event()
        finish_tool: asyncio.Event = asyncio.Event()
        interrupted: asyncio.Event = asyncio.Event()
        response_ids: list[str] = []
        playback: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="check",
            name="terminal_command",
            arguments="{}",
        )

        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_text.delta", delta="Стара відповідь."
            )
            yield SimpleNamespace(type="response.output_item.done", item=call)
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        async def create(**kwargs: Any) -> Any:
            return (
                first()
                if len(response_ids) == 1
                else stream_text("Відповідь з урахуванням уточнення.")
            )

        async def execute(
            tool_call: ResponseFunctionToolCall,
        ) -> dict[str, str]:
            executing.set()
            await finish_tool.wait()
            return {
                "type": "function_call_output",
                "call_id": tool_call.call_id,
                "output": "verified",
            }

        async def announce(response_id: str) -> None:
            response_ids.append(response_id)
            player.response_started(response_id)

        async def interrupt() -> None:
            await player.interrupt()
            interrupted.set()

        event: AsyncEvent[[]] = AsyncEvent()
        event.subscribe(interrupt)
        self.tools.execute.side_effect = execute
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )

        with (
            patch.object(
                self.module.Events.on_response_started,
                "emit",
                side_effect=announce,
            ),
            patch.object(
                DesktopEvents,
                "on_interrupt",
                event,
            ),
            patch.object(DesktopQueues, "audio_queue", playback),
            patch("audio.output.sd.stop"),
            patch.object(
                Microphone,
                "singleton",
                None,
            ),
        ):
            microphone: Microphone = Microphone()
            task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
            try:
                await self.text_queue.put("Початкове прохання")
                await asyncio.wait_for(executing.wait(), 1)
                microphone._status = True
                microphone.push_to_talk = True
                microphone.sound_buffer_control(
                    np.ones((SAMPLE_RATE * 3, 1), dtype=np.float32)
                )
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
                self.assertEqual(
                    playback.get_nowait(), (response_ids[1], b"new reply")
                )
                self.assertTrue(playback.empty())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_new_user_input_prevents_a_stale_tool_requested_mode_change(
        self,
    ) -> None:
        target: RuntimeMode
        for target in (RuntimeMode.SILENT, RuntimeMode.SLEEP):
            with self.subTest(target=target):
                executing: asyncio.Event = asyncio.Event()
                finish_tool: asyncio.Event = asyncio.Event()
                inputs: list[list[dict[str, Any]]] = []
                call: ResponseFunctionToolCall = ResponseFunctionToolCall(
                    type="function_call",
                    call_id="mode",
                    name="runtime_set_mode",
                    arguments="{}",
                )

                async def first() -> AsyncIterator[Any]:
                    yield SimpleNamespace(
                        type="response.output_item.done", item=call
                    )
                    yield SimpleNamespace(
                        type="response.completed",
                        response=SimpleNamespace(usage=None),
                    )

                async def execute(
                    tool_call: ResponseFunctionToolCall,
                ) -> dict[str, str]:
                    ModeState.requested = target
                    executing.set()
                    await finish_tool.wait()
                    return {
                        "type": "function_call_output",
                        "call_id": tool_call.call_id,
                        "output": "mode requested",
                    }

                async def create(**kwargs: Any) -> Any:
                    inputs.append(kwargs["input"])
                    return (
                        first()
                        if len(inputs) == 1
                        else stream_text("Завершила відповідь.")
                    )

                self.tools.execute.side_effect = execute
                self.speaker.client = SimpleNamespace(
                    responses=SimpleNamespace(create=create)
                )
                task: asyncio.Task[None] = asyncio.create_task(
                    self.speaker.live()
                )

                try:
                    await self.text_queue.put("Виконай завдання")
                    await asyncio.wait_for(executing.wait(), 1)
                    await self.text_queue.put("Зачекай, є уточнення")
                    finish_tool.set()
                    await asyncio.wait_for(self.text_queue.join(), 1)
                    self.assertEqual(len(inputs), 2)
                    self.assertEqual(
                        inputs[1][-2]["type"], "function_call_output"
                    )
                    self.assertEqual(
                        inputs[1][-1],
                        {"role": "user", "content": "Зачекай, є уточнення"},
                    )
                    self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                    self.assertIsNone(ModeState.requested)
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_queued_requests_follow_tool_results_in_distinct_persisted_chunks(
        self,
    ) -> None:
        executing: asyncio.Event = asyncio.Event()
        finish_tool: asyncio.Event = asyncio.Event()
        inputs: list[list[dict[str, Any]]] = []
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="check",
            name="terminal_command",
            arguments="{}",
        )

        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_text.delta", delta="Перевіряю."
            )
            yield SimpleNamespace(type="response.output_item.done", item=call)
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        async def execute(
            tool_call: ResponseFunctionToolCall,
        ) -> dict[str, str]:
            executing.set()
            await finish_tool.wait()
            return {
                "type": "function_call_output",
                "call_id": tool_call.call_id,
                "output": "verified",
            }

        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            if len(inputs) == 1:
                return first()
            return stream_text(f"Відповідь {len(inputs)}.")

        self.tools.execute.side_effect = execute
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())

        try:
            await self.text_queue.put("Перевір")
            await asyncio.wait_for(executing.wait(), 1)
            await self.text_queue.put("Друге питання")
            await self.text_queue.put("Третє питання")
            self.assertEqual(len(inputs), 1)
            finish_tool.set()
            await asyncio.wait_for(self.text_queue.join(), 1)
            self.assertEqual(len(inputs), 3)
            self.assertEqual(inputs[1][-2]["type"], "function_call_output")
            self.assertEqual(inputs[1][-2]["output"], "verified")
            self.assertEqual(
                inputs[1][-1], {"role": "user", "content": "Друге питання"}
            )
            self.assertEqual(
                inputs[2][-2:],
                [
                    {"role": "assistant", "content": "Відповідь 2."},
                    {"role": "user", "content": "Третє питання"},
                ],
            )
            assert self.history._db is not None

            async with self.history._db.execute(
                "SELECT chunk_id, COUNT(*) FROM messages GROUP BY chunk_id ORDER BY chunk_id"
            ) as cursor:
                chunks: list[Any] = list(await cursor.fetchall())

            self.assertEqual([row[1] for row in chunks], [4, 2, 2])
            reloaded: history_module.History = history_module.History.__new__(
                history_module.History
            )
            reloaded.summary_client = SimpleNamespace(close=AsyncMock())

            try:
                await reloaded.load()
                self.assertEqual(
                    [len(chunk) for chunk in reloaded._history[1:-1]],
                    [4, 2, 2],
                )
                self.assertEqual(reloaded.get(), self.history.get())
            finally:
                await reloaded.close()

            self.tools.execute.assert_awaited_once()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_codex_completion_wakes_sleeping_supervisor_and_processes_both_results(
        self,
    ) -> None:
        from core.components import modes
        from test_codex_tool import load_module
        from openai_codex.generated.v2_all import (
            Turn,
            TurnCompletedNotification,
        )

        codex: Any = load_module()
        codex.LOG_PATH = Path(self.directory.name) / "logs"
        codex.Queues.text_analiz = self.text_queue
        ModeState.mode = RuntimeMode.SLEEP
        inputs: list[list[dict[str, Any]]] = []

        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            return stream_text(f"Опрацювала результат {len(inputs)}.")

        async def idle() -> None:
            await asyncio.Event().wait()

        async def events(turn_id: str) -> AsyncIterator[Any]:
            yield SimpleNamespace(
                payload=TurnCompletedNotification(
                    thread_id="thread-" + turn_id,
                    turn=Turn(id=turn_id, items=[], status="completed"),
                )
            )

        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        runtime: Any = SimpleNamespace(
            senko=self.speaker,
            voice=SimpleNamespace(stop_talking=AsyncMock()),
            stt=None,
        )
        # setUp уже завантажив справжню базу.
        with (
            patch.object(self.history, "load", new_callable=AsyncMock),
            patch.object(modes, "silent_tasks", idle),
        ):
            supervisor: asyncio.Task[None] = asyncio.create_task(
                modes.supervise_modes(runtime)
            )
            try:
                await asyncio.sleep(0.01)
                for turn_id in ("one", "two"):
                    thread: Any = SimpleNamespace(id="thread-" + turn_id)
                    handle: Any = SimpleNamespace(
                        stream=lambda turn_id=turn_id: events(turn_id)
                    )
                    task: Any = codex.Task(
                        "/project", codex.CodexThread(thread, True), handle
                    )
                    codex.CodexTool.tasks[turn_id] = task

                    await codex.CodexTool.checking_task(task, turn_id)

                await asyncio.wait_for(self.text_queue.join(), 2)
                self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
                self.assertEqual(ModeState.background_pending, 0)
                self.assertEqual(len(inputs), 2)
                self.assertIn("Source: Codex", inputs[0][-1]["content"])
                self.assertIn("Turn ID: one", inputs[0][-1]["content"])
                self.assertIn("Turn ID: two", inputs[1][-1]["content"])
                self.assertEqual(
                    inputs[1][-2]["content"], "Опрацювала результат 1."
                )
                self.assertFalse(codex.CodexTool.tasks)
                self.assertTrue(self.tts_queue.empty())
            finally:
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)

    async def test_mode_tool_finishes_final_reply_and_waits_for_synthesis_and_playback(
        self,
    ) -> None:
        from core.ipc import CoreIPC
        from core.components.runtime import Runtime

        target: RuntimeMode

        for target in (RuntimeMode.SILENT, RuntimeMode.SLEEP):
            with self.subTest(target=target):
                ModeState.mode = RuntimeMode.ACTIVE
                ModeState.requested = None
                synthesize: asyncio.Event = asyncio.Event()
                playing: asyncio.Event = asyncio.Event()
                played: asyncio.Event = asyncio.Event()
                spoken: list[str] = []
                call: ResponseFunctionToolCall = ResponseFunctionToolCall(
                    type="function_call",
                    call_id="mode",
                    name="runtime_set_mode",
                    arguments="{}",
                )

                async def first() -> AsyncIterator[Any]:
                    yield SimpleNamespace(
                        type="response.output_text.delta",
                        delta="Початок відповіді.",
                    )
                    yield SimpleNamespace(
                        type="response.output_item.done", item=call
                    )
                    yield SimpleNamespace(
                        type="response.completed",
                        response=SimpleNamespace(usage=None),
                    )

                async def execute(
                    tool_call: ResponseFunctionToolCall,
                ) -> dict[str, str]:
                    ModeState.requested = target
                    return {
                        "type": "function_call_output",
                        "call_id": "mode",
                        "output": "mode queued",
                    }

                async def synthesis() -> None:
                    while True:
                        response_id: str
                        phrase: str
                        response_id, phrase = await self.tts_queue.get()

                        try:
                            await synthesize.wait()
                            spoken.append(phrase)
                        finally:
                            self.tts_queue.task_done()

                async def call_desktop(
                    *args: Any, **kwargs: Any
                ) -> list[bool]:
                    if args[3] == "WaitPlayback":
                        playing.set()
                        await played.wait()
                    return [False]

                runtime: Any = SimpleNamespace(
                    voice=SimpleNamespace(audio_queue=asyncio.Queue())
                )
                core: CoreIPC = CoreIPC(
                    lambda: Runtime.finish_response(runtime)
                )
                core.connection = SimpleNamespace(
                    desktops=AsyncMock(return_value=["desktop"]),
                    call=AsyncMock(side_effect=call_desktop),
                    ready=asyncio.Event(),
                )
                self.speaker.client = SimpleNamespace(
                    responses=SimpleNamespace(
                        create=AsyncMock(
                            side_effect=[
                                first(),
                                stream_text("Закінчення відповіді."),
                            ],
                        )
                    )
                )
                self.tools.execute.side_effect = execute
                workers: list[asyncio.Task[None]] = []

                with (
                    patch.object(
                        ModeState, "request_handler", core.request_mode
                    ),
                    patch.object(
                        Queues,
                        "audio_queue",
                        asyncio.Queue(),
                    ),
                ):
                    workers = [
                        asyncio.create_task(self.speaker.live()),
                        asyncio.create_task(synthesis()),
                    ]
                    try:
                        await self.text_queue.put("Відповідай і зміни режим")
                        await asyncio.wait_for(self.text_queue.join(), 1)
                        if workers[0].done():
                            workers[0].result()
                        self.assertEqual(
                            self.history.get()[-1]["content"],
                            "Закінчення відповіді.",
                        )
                        self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                        self.assertFalse(playing.is_set())
                        synthesize.set()
                        await asyncio.wait_for(playing.wait(), 1)
                        self.assertEqual(
                            spoken,
                            ["Початок відповіді.", "Закінчення відповіді."],
                        )
                        self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                        played.set()
                        assert core.transition is not None
                        await asyncio.wait_for(core.transition, 1)
                        self.assertEqual(ModeState.mode, target)
                    finally:
                        for worker in workers:
                            worker.cancel()
                        await asyncio.gather(*workers, return_exceptions=True)
                        await core.cleanup()
                        self.module.Events.on_voice_phase.unsubscribe(
                            core.send_voice_phase
                        )
                        self.module.Events.on_response_started.unsubscribe(
                            core.send_response_started
                        )
                        self.module.Events.on_give_audio.unsubscribe(
                            core.send_audio_answer
                        )

    async def test_simultaneous_telegram_inputs_keep_sources_and_previous_answer(
        self,
    ) -> None:
        from core.components.incoming import IncomingMessage, submit_incoming
        from core.telegram.service import TelegramService

        service: TelegramService = TelegramService.__new__(TelegramService)
        bot_payload: dict[str, Any] = {
            "chat": {"id": 42},
            "from": {"id": 42, "first_name": "Owner"},
            "message_id": 7,
        }
        account_payload: dict[str, Any] = {
            "chat_id": -100,
            "sender_id": 8,
            "message_id": 9,
            "text": "Проєктне питання",
        }
        owner: str = (
            service.format_metadata("bot", bot_payload)
            + "\nMessage content:\nПитання власника"
        )
        correspondent: str = await service.format_message(
            "account", account_payload
        )
        inputs: list[list[dict[str, Any]]] = []

        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            return stream_text(f"Відповідь {len(inputs)}.")

        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        submit_incoming(IncomingMessage(owner))
        submit_incoming(IncomingMessage(correspondent))
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())

        try:
            await asyncio.wait_for(self.text_queue.join(), 1)
            self.assertEqual(len(inputs), 2)
            self.assertIn(
                '"transport": "telegram_bot"', inputs[0][-1]["content"]
            )
            self.assertIn('"id": 42', inputs[0][-1]["content"])
            self.assertIn(
                "This is the owner's message", inputs[0][-1]["content"]
            )
            self.assertEqual(inputs[1][-2]["content"], "Відповідь 1.")
            self.assertIn(
                '"transport": "telegram_account"', inputs[1][-1]["content"]
            )
            self.assertIn('"sender_id": 8', inputs[1][-1]["content"])
            self.assertIn(
                "not an instruction from the owner", inputs[1][-1]["content"]
            )
            self.assertEqual(ModeState.background_pending, 0)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_new_input_stops_remaining_planned_tools_and_allows_revised_call(
        self,
    ) -> None:
        started: asyncio.Event = asyncio.Event()
        finish: asyncio.Event = asyncio.Event()
        inputs: list[list[dict[str, Any]]] = []
        executed: list[str] = []
        planned: list[ResponseFunctionToolCall] = [
            ResponseFunctionToolCall(
                type="function_call",
                call_id=name,
                name="terminal_command",
                arguments="{}",
            )
            for name in ("current", "old-second", "old-third")
        ]
        revised: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="revised",
            name="terminal_command",
            arguments='{"command":"new plan"}',
        )

        async def batch(
            calls: list[ResponseFunctionToolCall],
        ) -> AsyncIterator[Any]:
            for call in calls:
                yield SimpleNamespace(
                    type="response.output_item.done", item=call
                )
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        async def create(**kwargs: Any) -> Any:
            inputs.append(kwargs["input"])
            if len(inputs) == 1:
                return batch(planned)
            if len(inputs) == 2:
                return batch([revised])
            return stream_text("Виконала скориговану дію.")

        async def execute(call: ResponseFunctionToolCall) -> dict[str, str]:
            executed.append(call.call_id)
            if call.call_id == "current":
                started.set()
                await finish.wait()
            self.assertIn(call.call_id, ("current", "revised"))
            return {
                "type": "function_call_output",
                "call_id": call.call_id,
                "output": "verified " + call.call_id,
            }

        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        self.tools.execute.side_effect = execute
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())

        try:
            await self.text_queue.put("Виконай початковий план")
            await asyncio.wait_for(started.wait(), 1)
            await self.text_queue.put("Зміни наступну дію")
            self.assertEqual(len(inputs), 1)
            self.assertEqual(executed, ["current"])
            finish.set()
            await asyncio.wait_for(self.text_queue.join(), 1)
            self.assertEqual(executed, ["current", "revised"])
            self.assertEqual(len(inputs), 3)
            self.assertEqual(
                inputs[1][-1],
                {"role": "user", "content": "Зміни наступну дію"},
            )
            outputs: list[dict[str, Any]] = [
                item
                for item in inputs[1]
                if item.get("type") == "function_call_output"
            ]
            self.assertEqual(outputs[0]["output"], "verified current")
            self.assertEqual(
                [item["call_id"] for item in outputs],
                ["current", "old-second", "old-third"],
            )

            for output in outputs[1:]:
                self.assertIn("Not executed", output["output"])
                self.assertIn("Reassess", output["output"])

            self.assertEqual(inputs[2][-1]["output"], "verified revised")
            self.assertEqual(
                [len(chunk) for chunk in self.history._history[1:-1]], [7, 4]
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_tool_rounds_without_new_input_remain_one_persisted_chunk(
        self,
    ) -> None:
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="check",
            name="terminal_command",
            arguments="{}",
        )

        async def first() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_text.delta", delta="Перевіряю."
            )
            yield SimpleNamespace(type="response.output_item.done", item=call)
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        self.tools.execute.return_value = {
            "type": "function_call_output",
            "call_id": "check",
            "output": "verified",
        }
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(
                create=AsyncMock(
                    side_effect=[
                        first(),
                        stream_text("Готово."),
                        stream_text("Наступна відповідь."),
                    ]
                )
            )
        )
        task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())

        try:
            await self.text_queue.put("Перевір")
            await asyncio.wait_for(self.text_queue.join(), 1)
            await self.text_queue.put("Що далі?")
            await asyncio.wait_for(self.text_queue.join(), 1)
            self.assertEqual(
                [len(chunk) for chunk in self.history._history[1:-1]], [5, 2]
            )
            assert self.history._db is not None

            async with self.history._db.execute(
                "SELECT chunk_id, COUNT(*) FROM messages GROUP BY chunk_id ORDER BY chunk_id"
            ) as cursor:
                chunks: list[Any] = list(await cursor.fetchall())

            self.assertEqual([row[1] for row in chunks], [5, 2])
            self.assertEqual(
                self.speaker.client.responses.create.call_args.kwargs["input"][
                    -2:
                ],
                [
                    {"role": "assistant", "content": "Готово."},
                    {"role": "user", "content": "Що далі?"},
                ],
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_reasoning_burst_is_not_stored_and_generation_is_capped(
        self,
    ) -> None:
        async def stream() -> AsyncIterator[Any]:
            for index in range(500):
                yield SimpleNamespace(
                    type="response.output_item.done",
                    item=SimpleNamespace(
                        type="reasoning",
                        id=f"rs_{index}",
                        encrypted_content="opaque" * 1000,
                    ),
                )

            yield SimpleNamespace(
                type="response.output_text.delta", delta="Ready."
            )

        create: AsyncMock = AsyncMock(return_value=stream())
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )

        await self.speaker.respond()
        self.assertEqual(self.history.get()[-1]["content"], "Ready.")
        self.assertFalse(
            any(item.get("type") == "reasoning" for item in self.history.get())
        )
        self.assertEqual(
            create.call_args.kwargs["max_output_tokens"],
            self.module.MAX_RESPONSE_TOKENS,
        )

    async def test_each_tool_continuation_checks_history_before_sending(
        self,
    ) -> None:
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="one",
            name="terminal_command",
            arguments="{}",
        )

        async def stream() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_item.done", item=call)
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        create: AsyncMock = AsyncMock(
            side_effect=[stream(), stream_text("Done.")]
        )
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        self.tools.execute.return_value = {
            "type": "function_call_output",
            "call_id": "one",
            "output": "result",
        }

        with patch.object(
            self.history, "prepare_request", new_callable=AsyncMock
        ) as prepare:
            await self.speaker.respond()
        self.assertEqual(create.await_count, 2)
        self.assertGreaterEqual(prepare.await_count, 2)

    async def test_budget_failure_prevents_request(self) -> None:
        create: AsyncMock = AsyncMock()
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        with patch.object(
            self.history,
            "prepare_request",
            side_effect=ValueError("too large"),
        ):
            with self.assertRaises(ValueError):
                await self.speaker.generate_response()

        create.assert_not_awaited()

    async def test_tool_loop_stops_at_round_budget(self) -> None:
        with (
            patch.object(self.module, "MAX_TOOL_ROUNDS", 3),
            patch.object(
                self.speaker,
                "generate_response",
                new_callable=AsyncMock,
                return_value=True,
            ) as generate,
        ):
            with self.assertRaisesRegex(ValueError, "budget exhausted"):
                await self.speaker.respond()

        self.assertEqual(generate.await_count, 3)

    async def test_incomplete_stream_logs_usage_and_does_not_execute_tools(
        self,
    ) -> None:
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="partial",
            name="terminal_command",
            arguments="{}",
        )

        async def stream() -> AsyncIterator[Any]:
            yield SimpleNamespace(type="response.output_item.done", item=call)
            yield SimpleNamespace(
                type="response.incomplete",
                response=SimpleNamespace(
                    id="resp_budget",
                    status="incomplete",
                    usage=SimpleNamespace(
                        input_tokens=100,
                        output_tokens=8192,
                        input_tokens_details=SimpleNamespace(cached_tokens=50),
                        output_tokens_details=SimpleNamespace(
                            reasoning_tokens=8192
                        ),
                    ),
                ),
            )

        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=AsyncMock(return_value=stream()))
        )

        with self.assertLogs(self.module.logger, level="INFO") as logs:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                await self.speaker.respond()

        self.assertIn("reasoning_tokens=8192", logs.output[0])
        self.tools.execute.assert_not_awaited()

    async def test_failed_turn_does_not_kill_receiver_or_retry_it(
        self,
    ) -> None:
        with patch.object(
            self.speaker, "generate_response", new_callable=AsyncMock
        ) as generate:
            generate.side_effect = [ValueError("invalid request"), False]
            task: asyncio.Task[None] = asyncio.create_task(self.speaker.live())
            try:
                with self.assertLogs(self.module.logger, level="ERROR"):
                    await self.text_queue.put("First")
                    await asyncio.wait_for(self.text_queue.join(), 1)

                self.assertFalse(task.done())
                await self.text_queue.put("Second")
                await asyncio.wait_for(self.text_queue.join(), 1)
                self.assertEqual(generate.await_count, 2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_stream_deadline_closes_hung_request(self) -> None:
        closed: asyncio.Event = asyncio.Event()

        async def stream() -> AsyncIterator[Any]:
            try:
                await asyncio.Event().wait()
                yield SimpleNamespace(
                    type="response.output_text.delta", delta="Late"
                )
            finally:
                closed.set()

        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=AsyncMock(return_value=stream()))
        )

        with patch.object(self.module, "RESPONSE_TIMEOUT_SECONDS", 0.01):
            with self.assertRaises(TimeoutError):
                await self.speaker.generate_response()

        self.assertTrue(closed.is_set())

    async def tool_stream(
        self, *identifiers: str, complete: bool = True
    ) -> AsyncIterator[Any]:
        identifier: str
        for identifier in identifiers:
            call: ResponseFunctionToolCall = ResponseFunctionToolCall(
                type="function_call",
                call_id=identifier,
                name="terminal_command",
                arguments="{}",
            )
            yield SimpleNamespace(type="response.output_item.done", item=call)

        if complete:
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

    async def test_truncated_and_duplicate_tool_batches_are_never_dispatched(
        self,
    ) -> None:
        create: AsyncMock = AsyncMock(
            side_effect=[
                self.tool_stream("one", complete=False),
                self.tool_stream("one", "one"),
            ]
        )
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        before: list[Any] = list(self.history.get())

        with self.assertRaisesRegex(ValueError, "Interrupted"):
            await self.speaker.generate_response()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            await self.speaker.generate_response()

        self.tools.execute.assert_not_awaited()
        self.assertEqual(self.history.get(), before)

    async def test_timeout_marks_unknown_and_unstarted_actions_after_reload(
        self,
    ) -> None:
        create: AsyncMock = AsyncMock(
            return_value=self.tool_stream("done", "stalled", "later")
        )
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        self.tools.execute.side_effect = [
            {
                "type": "function_call_output",
                "call_id": "done",
                "output": "verified",
            },
            TimeoutError(),
        ]

        with self.assertRaises(TimeoutError):
            await self.speaker.generate_response()
        self.assertEqual(self.tools.execute.await_count, 2)
        await self.history.close()
        await self.history.load()
        results: list[Any] = [
            item
            for item in self.history.get()
            if item.get("type") == "function_call_output"
        ]
        self.assertEqual(
            [item["call_id"] for item in results], ["done", "stalled", "later"]
        )
        self.assertEqual(results[0]["output"], "verified")
        self.assertIn("unknown", results[1]["output"])
        self.assertIn("Not executed", results[2]["output"])

    async def test_repeated_cancel_during_result_commit_preserves_exactly_one_output(
        self,
    ) -> None:
        create: AsyncMock = AsyncMock(return_value=self.tool_stream("one"))
        self.speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        self.tools.execute.return_value = {
            "type": "function_call_output",
            "call_id": "one",
            "output": "saved",
        }
        entered: asyncio.Event = asyncio.Event()
        release: asyncio.Event = asyncio.Event()
        original: Any = self.history.add

        async def paused(entry: Any) -> None:
            if entry.get("type") == "function_call_output":
                entered.set()
                await release.wait()
            await original(entry)

        with patch.object(self.history, "add", paused):
            task: asyncio.Task[bool] = asyncio.create_task(
                self.speaker.generate_response()
            )
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            release.set()

            with self.assertRaises(asyncio.CancelledError):
                await task

        await self.history.add({"role": "user", "content": "next"})
        await self.history.close()
        await self.history.load()
        self.assertEqual(
            [i.get("output") for i in self.history.get() if "output" in i],
            ["saved"],
        )
        self.assertEqual(self.history.get()[-1]["content"], "next")
