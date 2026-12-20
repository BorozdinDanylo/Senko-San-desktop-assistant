# Перевіряємо порядок запису історії та озвучення після викликів
# інструментів.

import asyncio
import importlib
import sys
import tempfile
import types
import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

from senko import NewMessage
from core.components import Queues


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        root: str = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.dict("os.environ", SENKO_USAGE_DB=root + "/usage.db")
        )

    async def test_stream_tool_continuation_and_history_order(self):
        fake_tool = types.SimpleNamespace(
            tools_shamas=[],
            execute=AsyncMock(
                return_value={
                    'type': 'function_call_output',
                    'call_id': 'call',
                    'output': '{"success":true}',
                }
            ),
        )

        with patch.dict(
            sys.modules, {'tools': types.SimpleNamespace(Tool=fake_tool)}
        ):
            from senko.models.speaker import Speaker, Queues
        tool_patch: Any = patch("senko.models.speaker.Tool", fake_tool)
        tool_patch.start()
        self.addCleanup(tool_patch.stop)
        from openai.types.responses import ResponseFunctionToolCall

        call = ResponseFunctionToolCall(
            type='function_call',
            call_id='call',
            name='terminal_command',
            arguments='{"command":"true"}',
        )

        async def stream(events):
            for event in events:
                yield event

        client = AsyncMock(
            side_effect=[
                stream(
                    [
                        types.SimpleNamespace(
                            type='response.output_item.done', item=call
                        ),
                        types.SimpleNamespace(
                            type="response.completed",
                            response=types.SimpleNamespace(usage=None),
                        ),
                    ]
                ),
                stream(
                    [
                        types.SimpleNamespace(
                            type='response.output_text.delta', delta='Готово.'
                        ),
                        types.SimpleNamespace(
                            type='response.output_text.delta', delta=' Деталі'
                        ),
                    ]
                ),
                stream([]),
            ]
        )
        speaker = Speaker.__new__(Speaker)
        speaker.memory: Any = types.SimpleNamespace(
            context="", retrieve=AsyncMock()
        )
        speaker.vision_outputs: dict[str, Any] = {}
        text_queue = asyncio.Queue()

        class SpokenQueue(asyncio.Queue):
            async def put(self, item: tuple[str, str]) -> None:
                text: str = item[1]
                await super().put(item)
                if text == 'Готово.':
                    NewMessage.spoken(text)

        tts_queue = SpokenQueue()
        history = []

        async def add(item):
            history.append(item)

        speaker.history = types.SimpleNamespace(
            load=AsyncMock(),
            add=add,
            get=lambda: list(history),
            open_new_chunk=AsyncMock(),
            prepare_request=AsyncMock(),
        )
        speaker.client = types.SimpleNamespace(
            responses=types.SimpleNamespace(create=client)
        )
        NewMessage.clear()
        text_queue.put_nowait('Перевір')
        queues = patch.multiple(
            Queues, text_analiz=text_queue, tts_queue=tts_queue
        )
        queues.start()
        self.addCleanup(queues.stop)
        task = asyncio.create_task(speaker.live())

        try:
            first: tuple[str, str] = await asyncio.wait_for(tts_queue.get(), 1)
            second: tuple[str, str] = await asyncio.wait_for(
                tts_queue.get(), 1
            )
            self.assertEqual(first[1], 'Готово.')
            self.assertEqual(second, (first[0], ' Деталі'))
            self.assertEqual(len(first[0]), 32)
            fake_tool.execute.assert_awaited_once()
            self.assertEqual(client.await_count, 2)
            text_queue.put_nowait('Що далі?')

            for _ in range(30):
                if client.await_count == 3:
                    break
                await asyncio.sleep(0.01)

            history = client.call_args.kwargs['input']
            self.assertEqual(history[-1]['content'], 'Що далі?')
            self.assertEqual(history[-2]['content'], 'Готово. Деталі')
            self.assertTrue(
                any(
                    item.get('type') == 'function_call_output'
                    for item in history
                )
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            NewMessage.clear()

    async def test_silent_tool_sleep_saves_output_and_text_without_speaking(
        self,
    ) -> None:
        from core.components.mode import ModeState
        from senko_protocol.enum import RuntimeMode
        from openai.types.responses import ResponseFunctionToolCall

        fake_tool: Any = types.SimpleNamespace(
            tools_shamas=[], execute=AsyncMock()
        )

        with patch.dict(
            sys.modules, {"tools": types.SimpleNamespace(Tool=fake_tool)}
        ):
            module: Any = importlib.import_module("senko.models.speaker")
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="mode-call",
            name="runtime_set_mode",
            arguments='{"mode":"sleep"}',
        )

        async def execute(
            tool_call: ResponseFunctionToolCall,
        ) -> dict[str, str]:
            ModeState.requested = RuntimeMode.SLEEP
            return {
                "type": "function_call_output",
                "call_id": tool_call.call_id,
                "output": "transition requested",
            }

        async def stream() -> Any:
            yield types.SimpleNamespace(
                type="response.output_text.delta",
                delta="Завдання передано Codex.",
            )
            yield types.SimpleNamespace(
                type="response.output_item.done", item=call
            )
            yield types.SimpleNamespace(
                type="response.completed",
                response=types.SimpleNamespace(usage=None),
            )

        fake_tool.execute.side_effect = execute
        speaker: Any = module.Speaker.__new__(module.Speaker)
        speaker.memory: Any = types.SimpleNamespace(
            context="", retrieve=AsyncMock()
        )
        speaker.vision_outputs: dict[str, Any] = {}
        history: list[dict[str, Any]] = []

        async def add(item: dict[str, Any]) -> None:
            history.append(item)

        speaker.history = types.SimpleNamespace(
            add=add,
            get=lambda: list(history),
            open_new_chunk=AsyncMock(),
            prepare_request=AsyncMock(),
        )

        async def final() -> Any:
            yield types.SimpleNamespace(
                type="response.output_text.delta", delta="Роботу збережено."
            )

        create: AsyncMock = AsyncMock(side_effect=[stream(), final()])
        speaker.client = types.SimpleNamespace(
            responses=types.SimpleNamespace(create=create)
        )
        text_queue: asyncio.Queue[str] = asyncio.Queue()
        tts_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        text_queue.put_nowait("Continue work")
        NewMessage.clear()

        with (
            patch.multiple(
                ModeState,
                mode=RuntimeMode.SILENT,
                silent=True,
                requested=None,
                changed=asyncio.Event(),
                background_pending=0,
                publish=None,
            ),
            patch.multiple(
                Queues,
                text_analiz=text_queue,
                tts_queue=tts_queue,
            ),
            patch.object(module, "Tool", fake_tool),
            patch.object(
                module.Events.on_response_started,
                "emit",
                new_callable=AsyncMock,
            ) as started,
        ):
            task: asyncio.Task[None] = asyncio.create_task(speaker.live())
            try:
                await asyncio.wait_for(ModeState.changed.wait(), 1)
                self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
                self.assertTrue(
                    any(
                        item.get("call_id") == "mode-call"
                        and item.get("type") == "function_call_output"
                        for item in history
                    )
                )
                self.assertTrue(
                    any(
                        item.get("content") == "Завдання передано Codex."
                        for item in history
                    )
                )
                self.assertTrue(tts_queue.empty())
                started.assert_not_awaited()
                self.assertEqual(create.await_count, 2)
                self.assertEqual(history[-1]["content"], "Роботу збережено.")
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                NewMessage.clear()

    async def test_tts_discards_synthesis_from_previous_generation(self):
        fish = types.ModuleType('fishaudio')
        fish_client = types.ModuleType('fishaudio.client')
        fish_client.AsyncFishAudio = object
        utils = types.ModuleType('fishaudio.utils')
        utils.play = lambda audio: None

        with (
            patch.dict(
                sys.modules,
                {
                    'fishaudio': fish,
                    'fishaudio.client': fish_client,
                    'fishaudio.utils': utils,
                },
            ),
            patch.dict(
                'os.environ',
                {'SENKO_SAN_API_KEY': 'test', 'SENKO_SAN_VOICE_ID': 'test'},
            ),
        ):
            module = importlib.import_module('voice.model.senko')
        voice = module.SenkoVoice.__new__(module.SenkoVoice)
        tts_queue = asyncio.Queue()
        queues = patch.object(module.Queues, 'tts_queue', tts_queue)
        queues.start()
        self.addCleanup(queues.stop)
        voice.audio_queue = asyncio.Queue()
        started = asyncio.Event()
        release = asyncio.Event()

        async def convert(**kwargs):
            started.set()
            await release.wait()
            return b'audio'

        voice.client = types.SimpleNamespace(
            tts=types.SimpleNamespace(convert=convert)
        )
        NewMessage.clear()
        NewMessage.add_text('Старе.')
        tts_queue.put_nowait(('old-response', 'Старе.'))
        task = asyncio.create_task(voice.tts_worker())

        try:
            await asyncio.wait_for(started.wait(), 1)
            await voice.stop_talking()
            release.set()
            await asyncio.sleep(0.01)
            self.assertTrue(voice.audio_queue.empty())
            NewMessage.add_text('Нове.')
            tts_queue.put_nowait(('new-response', 'Нове.'))
            audio = await asyncio.wait_for(voice.audio_queue.get(), 1)
            self.assertEqual(audio['text'], 'Нове.')
            self.assertEqual(audio['response_id'], 'new-response')
            self.assertEqual(audio['generation'], NewMessage.generation)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            NewMessage.clear()
