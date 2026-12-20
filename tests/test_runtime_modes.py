# Перевіряємо переходи між режимами під час обробки й доставки
# відповіді.

"""Offline lifecycle, todo, CLI and tray contracts for runtime modes."""

import asyncio
from collections.abc import Callable
import importlib
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from dbus_fast import Variant
from typer.testing import CliRunner, Result

from core.components.mode import ModeState
from core.components import modes
from core.components.queues import Queues
from core.components.incoming import IncomingMessage, submit_incoming
from senko_client.ipc import DesktopIPC, DesktopService
from senko_client.senko_cli import app
from senko_client.tray import mode_pixmaps, microphone_pixmaps
from senko_client.tray_menu import TrayMenu
from senko_protocol.enum import RuntimeMode, MicrophoneActions


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.001)


class RuntimeModesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        root: str = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.dict("os.environ", SENKO_USAGE_DB=root + "/usage.db")
        )
        self.state: Any = patch.multiple(
            ModeState,
            mode=RuntimeMode.SLEEP,
            changed=asyncio.Event(),
            pending_voice=None,
            activity="idle",
            work_goal="",
            publish_work=None,
            silent=False,
            requested=None,
            background_pending=0,
            input_generation=0,
            publish=None,
            request_handler=None,
        )
        self.state.start()
        self.addCleanup(self.state.stop)
        self.queues: Any = patch.multiple(
            Queues,
            audio_queue=asyncio.Queue(),
            text_analiz=asyncio.Queue(),
            tts_queue=asyncio.Queue(),
        )
        self.queues.start()
        self.addCleanup(self.queues.stop)

    async def test_response_drain_covers_transcription_generation_synthesis_and_delivery(
        self,
    ) -> None:
        from core.components.runtime import Runtime
        import os

        whisper: ModuleType = ModuleType("faster_whisper")
        whisper.WhisperModel = object
        fish: ModuleType = ModuleType("fishaudio")
        fish_client: ModuleType = ModuleType("fishaudio.client")
        fish_client.AsyncFishAudio = object

        with (
            patch.dict(
                sys.modules,
                {
                    "faster_whisper": whisper,
                    "fishaudio": fish,
                    "fishaudio.client": fish_client,
                },
            ),
            patch.dict(
                os.environ,
                {"SENKO_SAN_API_KEY": "test", "SENKO_SAN_VOICE_ID": "test"},
            ),
        ):
            recognition: Any = importlib.import_module("listener.whisper.stt")
            synthesis: Any = importlib.import_module("voice.model.senko")

        stt: Any = recognition.SpeechToText.__new__(recognition.SpeechToText)
        stt.transcribe = AsyncMock(return_value="recorded phrase")
        voice: Any = synthesis.SenkoVoice.__new__(synthesis.SenkoVoice)
        voice.audio_queue = asyncio.Queue()
        generated: asyncio.Event = asyncio.Event()
        synthesizing: asyncio.Event = asyncio.Event()
        synthesized: asyncio.Event = asyncio.Event()
        delivering: asyncio.Event = asyncio.Event()
        delivered: asyncio.Event = asyncio.Event()

        async def convert(**kwargs: Any) -> bytes:
            synthesizing.set()
            await synthesized.wait()
            return b"reply audio"

        voice.client = SimpleNamespace(tts=SimpleNamespace(convert=convert))

        async def respond() -> None:
            phrase: str = await Queues.text_analiz.get()
            try:
                self.assertEqual(phrase, "recorded phrase")
                await generated.wait()
                await Queues.tts_queue.put(("response", "spoken reply"))
            finally:
                Queues.text_analiz.task_done()

        async def send(*args: Any) -> None:
            delivering.set()
            await delivered.wait()

        from core.components.events import Events as CoreEvents

        with patch.object(CoreEvents.on_give_audio, "emit", side_effect=send):
            await Queues.audio_queue.put(object())
            workers: list[asyncio.Task[None]] = [
                asyncio.create_task(work())
                for work in (
                    stt.worker,
                    respond,
                    voice.tts_worker,
                    voice.speak,
                )
            ]
            drain: asyncio.Task[None] = asyncio.create_task(
                Runtime.finish_response(SimpleNamespace(voice=voice))
            )

            try:
                await until(
                    lambda: (
                        Queues.audio_queue.empty()
                        and Queues.text_analiz.empty()
                    )
                )
                self.assertFalse(drain.done())
                generated.set()
                await asyncio.wait_for(synthesizing.wait(), 1)
                self.assertFalse(drain.done())
                synthesized.set()
                await asyncio.wait_for(delivering.wait(), 1)
                self.assertFalse(drain.done())
                delivered.set()
                await asyncio.wait_for(drain, 1)
            finally:
                drain.cancel()
                worker: asyncio.Task[None]
                for worker in workers:
                    worker.cancel()
                await asyncio.gather(drain, *workers, return_exceptions=True)

    async def test_silent_voice_notice_is_queued_after_active_workers_start(
        self,
    ) -> None:
        from tools.runtime import RuntimeTool

        ModeState.mode = RuntimeMode.SILENT
        await RuntimeTool.queue_voice("Коротке важливе повідомлення")
        self.assertEqual(ModeState.requested, RuntimeMode.ACTIVE)
        self.assertTrue(Queues.tts_queue.empty())
        ModeState.set(RuntimeMode.ACTIVE)

        async def idle() -> None:
            await asyncio.Event().wait()

        runtime: Any = SimpleNamespace(
            senko=SimpleNamespace(
                history=SimpleNamespace(load=AsyncMock()),
                update_content=AsyncMock(),
                live=idle,
            ),
            voice=SimpleNamespace(
                tts_worker=idle, speak=idle, stop_talking=AsyncMock()
            ),
            stt=None,
        )
        recognition: ModuleType = ModuleType("listener.whisper.stt")
        recognition.SpeechToText = lambda: SimpleNamespace(worker=idle)

        with patch.dict(sys.modules, {"listener.whisper.stt": recognition}):
            supervisor: asyncio.Task[None] = asyncio.create_task(
                modes.supervise_modes(runtime)
            )
            try:
                await until(lambda: not Queues.tts_queue.empty())
                queued: tuple[str, str] = Queues.tts_queue.get_nowait()
                text: str = queued[1]
                Queues.tts_queue.task_done()
                self.assertEqual(text, "Коротке важливе повідомлення")
                self.assertIsNone(ModeState.pending_voice)
            finally:
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)

    async def test_nonactive_mode_decision_cancels_staged_voice(self) -> None:
        from tools.runtime import RuntimeTool

        ModeState.mode = RuntimeMode.SILENT
        await RuntimeTool.queue_voice("superseded notice")
        await RuntimeTool.set_mode(RuntimeMode.SILENT)
        self.assertIsNone(ModeState.pending_voice)
        self.assertEqual(ModeState.requested, RuntimeMode.SILENT)

    async def test_new_input_discards_staged_voice_notice(self) -> None:
        from senko.models.speaker import Speaker

        speaker: Any = Speaker.__new__(Speaker)
        speaker.memory = SimpleNamespace(retrieve=AsyncMock())
        speaker.history = SimpleNamespace(add=AsyncMock())
        ModeState.pending_voice = "stale notice"

        await speaker.accept_input("new owner request")
        self.assertIsNone(ModeState.pending_voice)

    async def test_recorded_mode_change_waits_for_response_and_playback(
        self,
    ) -> None:
        from core.ipc import CoreIPC

        target: RuntimeMode
        for target in (RuntimeMode.SILENT, RuntimeMode.SLEEP):
            with self.subTest(target=target):
                ModeState.mode = RuntimeMode.ACTIVE
                generated: asyncio.Event = asyncio.Event()
                playback: asyncio.Event = asyncio.Event()
                drain: AsyncMock = AsyncMock(side_effect=generated.wait)
                core: CoreIPC = CoreIPC(drain)

                async def call(*args: Any, **kwargs: Any) -> list[bool]:
                    if args[3] == "FinishPushToTalk":
                        return [True]
                    self.assertEqual(args[3], "WaitPlayback")
                    await playback.wait()
                    return []

                core.connection = SimpleNamespace(
                    desktops=AsyncMock(return_value=["desktop"]),
                    call=AsyncMock(side_effect=call),
                )

                try:
                    await core.request_mode(target)
                    self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                    await until(lambda: drain.await_count == 1)
                    self.assertEqual(core.connection.call.await_count, 1)
                    generated.set()
                    await until(lambda: core.connection.call.await_count == 2)
                    self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                    playback.set()
                    assert core.transition is not None
                    await asyncio.wait_for(core.transition, 1)
                    self.assertEqual(ModeState.mode, target)
                finally:
                    await core.cleanup()
                    from core.components.events import Events as CoreEvents

                    CoreEvents.on_voice_phase.unsubscribe(
                        core.send_voice_phase
                    )
                    CoreEvents.on_response_started.unsubscribe(
                        core.send_response_started
                    )
                    CoreEvents.on_give_audio.unsubscribe(
                        core.send_audio_answer
                    )

    async def test_mode_change_without_recording_waits_for_response_and_playback(
        self,
    ) -> None:
        from core.ipc import CoreIPC

        target: RuntimeMode
        for target in (RuntimeMode.SILENT, RuntimeMode.SLEEP):
            with self.subTest(target=target):
                ModeState.mode = RuntimeMode.ACTIVE
                generated: asyncio.Event = asyncio.Event()
                playback: asyncio.Event = asyncio.Event()
                drain: AsyncMock = AsyncMock(side_effect=generated.wait)
                core: CoreIPC = CoreIPC(drain)

                async def call(*args: Any, **kwargs: Any) -> list[bool]:
                    if args[3] == "FinishPushToTalk":
                        return [False]
                    self.assertEqual(args[3], "WaitPlayback")
                    await playback.wait()
                    return []

                core.connection = SimpleNamespace(
                    desktops=AsyncMock(return_value=["desktop"]),
                    call=AsyncMock(side_effect=call),
                )

                try:
                    await core.request_mode(target)
                    self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                    await until(lambda: drain.await_count == 1)
                    self.assertEqual(core.connection.call.await_count, 1)
                    generated.set()
                    await until(lambda: core.connection.call.await_count == 2)
                    self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
                    playback.set()
                    assert core.transition is not None
                    await asyncio.wait_for(core.transition, 1)
                    self.assertEqual(ModeState.mode, target)
                finally:
                    await core.cleanup()
                    from core.components.events import Events as CoreEvents

                    CoreEvents.on_voice_phase.unsubscribe(
                        core.send_voice_phase
                    )
                    CoreEvents.on_response_started.unsubscribe(
                        core.send_response_started
                    )
                    CoreEvents.on_give_audio.unsubscribe(
                        core.send_audio_answer
                    )

    async def test_new_target_during_recording_flush_still_waits_for_reply(
        self,
    ) -> None:
        from core.ipc import CoreIPC
        from core.components.events import Events as CoreEvents

        ModeState.mode = RuntimeMode.ACTIVE
        flushing: asyncio.Event = asyncio.Event()
        flushed: asyncio.Event = asyncio.Event()
        generated: asyncio.Event = asyncio.Event()
        core: CoreIPC = CoreIPC(generated.wait)

        async def call(*args: Any, **kwargs: Any) -> list[bool]:
            if args[3] == "FinishPushToTalk":
                flushing.set()
                await flushed.wait()
                return [True]
            return []

        core.connection = SimpleNamespace(
            desktops=AsyncMock(return_value=["desktop"]),
            call=AsyncMock(side_effect=call),
        )
        request: asyncio.Task[None] = asyncio.create_task(
            core.request_mode(RuntimeMode.SILENT)
        )

        try:
            await asyncio.wait_for(flushing.wait(), 1)
            await core.request_mode(RuntimeMode.SLEEP)
            flushed.set()
            await asyncio.wait_for(request, 1)
            self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
            self.assertEqual(core.pending_mode, RuntimeMode.SLEEP)
            core.connection.call.assert_awaited_once()
            generated.set()
            assert core.transition is not None
            await asyncio.wait_for(core.transition, 1)
            self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
        finally:
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
            await core.cleanup()
            CoreEvents.on_voice_phase.unsubscribe(core.send_voice_phase)
            CoreEvents.on_response_started.unsubscribe(
                core.send_response_started
            )
            CoreEvents.on_give_audio.unsubscribe(core.send_audio_answer)

    async def test_latest_pending_mode_wins_and_active_cancels_pending_sleep(
        self,
    ) -> None:
        from core.ipc import CoreIPC
        from core.components.events import Events as CoreEvents

        ModeState.mode = RuntimeMode.ACTIVE
        generated: asyncio.Event = asyncio.Event()
        core: CoreIPC = CoreIPC(generated.wait)
        core.connection = SimpleNamespace(
            desktops=AsyncMock(return_value=["desktop"]),
            call=AsyncMock(return_value=[True]),
        )

        try:
            await core.request_mode(RuntimeMode.SLEEP)
            await core.request_mode(RuntimeMode.SILENT)
            self.assertEqual(core.pending_mode, RuntimeMode.SILENT)
            core.connection.call.assert_awaited_once()
            await core.request_mode(RuntimeMode.ACTIVE)
            self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
            self.assertIsNone(core.pending_mode)
            generated.set()
            await asyncio.sleep(0.01)
            self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
        finally:
            await core.cleanup()
            CoreEvents.on_voice_phase.unsubscribe(core.send_voice_phase)
            CoreEvents.on_response_started.unsubscribe(
                core.send_response_started
            )
            CoreEvents.on_give_audio.unsubscribe(core.send_audio_answer)

    async def test_silent_to_sleep_waits_for_current_response(self) -> None:
        from core.ipc import CoreIPC
        from core.components.events import Events as CoreEvents

        ModeState.mode = RuntimeMode.SILENT
        finished: asyncio.Event = asyncio.Event()
        core: CoreIPC = CoreIPC(finished.wait)
        core.connection = SimpleNamespace(
            desktops=AsyncMock(return_value=["desktop"]), call=AsyncMock()
        )

        try:
            await core.request_mode(RuntimeMode.SLEEP)
            self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
            await asyncio.sleep(0.01)
            self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
            finished.set()
            assert core.transition is not None
            await asyncio.wait_for(core.transition, 1)
            self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
            core.connection.call.assert_not_awaited()
        finally:
            await core.cleanup()
            CoreEvents.on_voice_phase.unsubscribe(core.send_voice_phase)
            CoreEvents.on_response_started.unsubscribe(
                core.send_response_started
            )
            CoreEvents.on_give_audio.unsubscribe(core.send_audio_answer)

    async def test_new_input_during_playback_is_drained_before_sleep(
        self,
    ) -> None:
        from core.ipc import CoreIPC
        from core.components.events import Events as CoreEvents

        ModeState.mode = RuntimeMode.ACTIVE
        playing: asyncio.Event = asyncio.Event()
        played: asyncio.Event = asyncio.Event()
        next_response: asyncio.Event = asyncio.Event()
        drain_count: int = 0

        async def drain() -> None:
            nonlocal drain_count
            drain_count += 1
            if drain_count > 1:
                await next_response.wait()

        async def call(*args: Any, **kwargs: Any) -> list[bool]:
            if args[3] == "WaitPlayback":
                playing.set()
                await played.wait()
            return [False]

        core: CoreIPC = CoreIPC(drain)
        core.connection = SimpleNamespace(
            desktops=AsyncMock(return_value=["desktop"]),
            call=AsyncMock(side_effect=call),
        )

        try:
            await core.request_mode(RuntimeMode.SLEEP)
            await asyncio.wait_for(playing.wait(), 1)
            ModeState.input_generation += 1
            played.set()
            await until(lambda: drain_count == 2)
            self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
            next_response.set()
            assert core.transition is not None
            await asyncio.wait_for(core.transition, 1)
            self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
            self.assertEqual(core.connection.call.await_count, 3)
        finally:
            await core.cleanup()
            CoreEvents.on_voice_phase.unsubscribe(core.send_voice_phase)
            CoreEvents.on_response_started.unsubscribe(
                core.send_response_started
            )
            CoreEvents.on_give_audio.unsubscribe(core.send_audio_answer)

    async def test_codex_arrival_at_sleep_commit_keeps_dialogue_awake(
        self,
    ) -> None:
        from core.ipc import CoreIPC
        from core.components.events import Events as CoreEvents

        ModeState.mode = RuntimeMode.ACTIVE

        async def call(*args: Any, **kwargs: Any) -> list[bool]:
            if args[3] == "WaitPlayback":
                ModeState.wake_for_background()
            return [False]

        core: CoreIPC = CoreIPC(AsyncMock())
        core.connection = SimpleNamespace(
            desktops=AsyncMock(return_value=["desktop"]),
            call=AsyncMock(side_effect=call),
        )

        try:
            await core.request_mode(RuntimeMode.SLEEP)
            assert core.transition is not None
            await asyncio.wait_for(core.transition, 1)
            self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
            self.assertEqual(ModeState.background_pending, 1)
        finally:
            await core.cleanup()
            CoreEvents.on_voice_phase.unsubscribe(core.send_voice_phase)
            CoreEvents.on_response_started.unsubscribe(
                core.send_response_started
            )
            CoreEvents.on_give_audio.unsubscribe(core.send_audio_answer)

    async def test_sleep_wakes_on_background_but_active_is_preserved(
        self,
    ) -> None:
        self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
        ModeState.wake_for_background()
        self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
        self.assertTrue(ModeState.changed.is_set())
        ModeState.set(RuntimeMode.ACTIVE)
        ModeState.wake_for_background()
        self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)

    async def test_supervisor_releases_audio_workers_and_retains_background_results(
        self,
    ) -> None:
        running: set[str] = set()

        async def work(name: str) -> None:
            running.add(name)
            try:
                await asyncio.Event().wait()
            finally:
                running.remove(name)

        runtime: Any = SimpleNamespace(
            senko=SimpleNamespace(
                history=SimpleNamespace(load=AsyncMock()),
                update_content=AsyncMock(),
                live=lambda: work("llm"),
            ),
            voice=SimpleNamespace(
                tts_worker=lambda: work("tts"),
                speak=lambda: work("speak"),
                stop_talking=AsyncMock(),
            ),
            stt=None,
        )
        recognition: ModuleType = ModuleType("listener.whisper.stt")
        recognition.SpeechToText = lambda: SimpleNamespace(
            worker=lambda: work("stt")
        )

        with (
            patch.dict(sys.modules, {"listener.whisper.stt": recognition}),
            patch.object(
                modes,
                "silent_tasks",
                new=lambda: work("todo"),
            ),
        ):
            supervisor: asyncio.Task[None] = asyncio.create_task(
                modes.supervise_modes(runtime)
            )
            try:
                await until(
                    lambda: runtime.senko.update_content.await_count == 1
                )
                self.assertEqual(running, set())
                self.assertIsNone(runtime.stt)
                ModeState.set(RuntimeMode.ACTIVE)
                await until(lambda: running == {"llm", "tts", "speak", "stt"})
                ModeState.set(RuntimeMode.SILENT)
                await until(lambda: running == {"llm", "todo"})
                self.assertIsNone(runtime.stt)
                ModeState.set(RuntimeMode.SLEEP)
                await until(lambda: not running)
                await Queues.text_analiz.put(
                    "[Background Codex Task Result]\nverified result"
                )
                ModeState.wake_for_background()
                await until(lambda: running == {"llm", "todo"})
                self.assertIn(
                    "verified result", Queues.text_analiz.get_nowait()
                )
                Queues.text_analiz.task_done()
                notices: list[str] = [
                    call.args[1]
                    for call in runtime.senko.update_content.call_args_list
                ]
                self.assertEqual(
                    notices,
                    [
                        f"Runtime mode changed to {value}."
                        for value in (
                            "sleep",
                            "active",
                            "silent",
                            "sleep",
                            "silent",
                        )
                    ],
                )
            finally:
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)

            self.assertEqual(running, set())
            runtime.senko.history.load.assert_awaited_once()

    async def test_supervisor_retains_telegram_during_sleep_wake_transition(
        self,
    ) -> None:
        async def idle() -> None:
            await asyncio.Event().wait()

        runtime: Any = SimpleNamespace(
            senko=SimpleNamespace(
                history=SimpleNamespace(load=AsyncMock()),
                update_content=AsyncMock(),
                live=idle,
            ),
            voice=SimpleNamespace(stop_talking=AsyncMock()),
            stt=None,
        )

        with patch.object(modes, "silent_tasks", idle):
            supervisor: asyncio.Task[None] = asyncio.create_task(
                modes.supervise_modes(runtime)
            )
            try:
                await until(
                    lambda: runtime.senko.update_content.await_count == 1
                )
                incoming: IncomingMessage = IncomingMessage("Telegram wake-up")
                submit_incoming(incoming)
                await until(
                    lambda: runtime.senko.update_content.await_count == 2
                )
                ModeState.set(RuntimeMode.SLEEP)
                await until(
                    lambda: runtime.senko.update_content.await_count == 3
                )
                ModeState.wake_for_event()
                await until(
                    lambda: runtime.senko.update_content.await_count == 4
                )
                self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
                self.assertIs(Queues.text_analiz.get_nowait(), incoming)
                Queues.text_analiz.task_done()
            finally:
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)

    async def test_silent_repeats_unchanged_work_then_discovers_once_and_sleeps(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / "todo.md"
            path.write_text(
                "# Senko-San tasks\n\n## T-123456abcdef\n- description: Check result\n- status: pending\n- priority: normal\n- created: 2026-01-01T00:00:00+00:00\n- effort: unknown\n"
            )
            tools: Any = SimpleNamespace(CodexTool=SimpleNamespace(tasks={}))
            ModeState.mode = RuntimeMode.SILENT

            with patch.dict(sys.modules, {"tools": tools}):
                worker: asyncio.Task[None] = asyncio.create_task(
                    modes.silent_tasks(path, 0.005)
                )
                try:
                    message: str = await asyncio.wait_for(
                        Queues.text_analiz.get(), 1
                    )
                    self.assertIn(path.read_text(), message)
                    await asyncio.sleep(0.02)
                    self.assertTrue(Queues.text_analiz.empty())
                    Queues.text_analiz.task_done()
                    self.assertEqual(
                        await asyncio.wait_for(Queues.text_analiz.get(), 1),
                        message,
                    )
                    path.write_text(
                        path.read_text().replace(
                            "status: pending", "status: completed"
                        )
                    )
                    Queues.text_analiz.task_done()
                    message = await asyncio.wait_for(
                        Queues.text_analiz.get(), 1
                    )
                    self.assertIn("Make one attempt", message)
                    self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
                    Queues.text_analiz.task_done()
                    await until(lambda: ModeState.mode == RuntimeMode.SLEEP)
                    self.assertTrue(Queues.text_analiz.empty())
                finally:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

    async def test_silent_initializes_and_continues_newly_discovered_work(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / "todo.md"
            tools: Any = SimpleNamespace(CodexTool=SimpleNamespace(tasks={}))
            ModeState.mode = RuntimeMode.SILENT

            with patch.dict(sys.modules, {"tools": tools}):
                worker: asyncio.Task[None] = asyncio.create_task(
                    modes.silent_tasks(path, 0.005)
                )
                try:
                    message: str = await asyncio.wait_for(
                        Queues.text_analiz.get(), 1
                    )
                    self.assertTrue(path.exists())
                    self.assertIn("Make one attempt", message)
                    path.write_text(
                        "# Senko-San tasks\n\n## T-123456abcdef\n- description: Useful follow-up\n- status: pending\n- priority: normal\n- created: 2026-01-01T00:00:00+00:00\n- effort: unknown\n"
                    )
                    Queues.text_analiz.task_done()
                    self.assertIn(
                        "Useful follow-up",
                        await asyncio.wait_for(Queues.text_analiz.get(), 1),
                    )
                    self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
                    Queues.text_analiz.task_done()
                finally:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

    async def test_silent_waits_for_codex_and_sleeps_on_unreadable_store(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / "todo.md"
            tools: Any = SimpleNamespace(
                CodexTool=SimpleNamespace(tasks={"turn": object()})
            )
            ModeState.mode = RuntimeMode.SILENT

            with patch.dict(sys.modules, {"tools": tools}):
                worker: asyncio.Task[None] = asyncio.create_task(
                    modes.silent_tasks(path, 0.005)
                )
                try:
                    await until(lambda: ModeState.activity == "codex")
                    self.assertTrue(Queues.text_analiz.empty())
                    self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
                    tools.CodexTool.tasks.clear()
                    path.write_text("invalid store")
                    await until(lambda: ModeState.mode == RuntimeMode.SLEEP)
                finally:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

    async def test_microphone_wakes_core_and_mode_releases_devices(
        self,
    ) -> None:
        microphone: Any = SimpleNamespace(
            status=False,
            active=False,
            push_to_talk=False,
            set_status=AsyncMock(),
            stop_streaming=AsyncMock(),
            toggle_push_to_talk=AsyncMock(),
        )
        connection: Any = SimpleNamespace(
            call=AsyncMock(return_value=["active"])
        )
        service: DesktopService = DesktopService(microphone, connection)
        # Перевіряємо реалізацію служби D-Bus напряму, оминаючи
        # транспортні декоратори.
        await service.wake_core()
        connection.call.assert_awaited_once()
        self.assertEqual(connection.call.call_args.args[-1], ["active"])
        desktop: DesktopIPC = DesktopIPC.__new__(DesktopIPC)
        desktop.service = service
        desktop.mode = RuntimeMode.SLEEP
        desktop.mode_lock = asyncio.Lock()
        desktop.microphone = microphone
        desktop.player = SimpleNamespace(
            start=lambda: None, stop=AsyncMock(), interrupt=AsyncMock()
        )

        await desktop.apply_mode(RuntimeMode.ACTIVE)
        microphone.set_status.assert_awaited_once_with(MicrophoneActions.ON)
        microphone.push_to_talk = True

        await desktop.apply_mode(RuntimeMode.SILENT)
        self.assertFalse(microphone.push_to_talk)
        microphone.stop_streaming.assert_awaited_once()
        desktop.player.stop.assert_awaited_once()
        desktop.player.interrupt.assert_awaited_once()
        desktop.player.receive_audio = AsyncMock()
        desktop.receive_audio("late", b"audio")
        desktop.player.receive_audio.assert_not_called()

    async def test_runtime_tools_validate_and_request_transition_after_tool_output(
        self,
    ) -> None:
        package: ModuleType = ModuleType("tools")
        package.__path__ = [
            str(Path(__file__).resolve().parents[1] / "core/src/tools")
        ]
        with patch.dict(sys.modules, {"tools": package}):
            module: Any = importlib.import_module("tools.runtime")
            await module.RuntimeTool.set_mode("silent")
            self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
            self.assertEqual(ModeState.requested, RuntimeMode.SILENT)

            with self.assertRaises(ValueError):
                await module.RuntimeTool.set_mode("invalid")
            self.assertEqual(await module.RuntimeTool.get_mode(), "sleep")
            self.assertIn("runtime_set_mode", module.Tool.tools)
            await module.RuntimeTool.set_work_goal("T-123: Verify tray")
            self.assertEqual(ModeState.work_goal, "T-123: Verify tray")
            self.assertIn("runtime_set_work_goal", module.Tool.tools)

    async def test_tray_menu_actions_and_nested_wire_layout(self) -> None:
        action: AsyncMock = AsyncMock()
        menu: TrayMenu = TrayMenu(action)
        layout: list[Any] = menu.layout(0, -1, [])
        self.assertEqual([child.value[0] for child in layout[2]], [1, 4])
        runtime_submenu: Any = layout[2][1].value
        self.assertEqual(
            [child.value[0] for child in runtime_submenu[2]], [5, 6, 7]
        )
        Variant("(ia{sv}av)", layout)
        member: str
        value: str

        for member, value in menu.actions.values():
            await menu.action(member, value)
        self.assertEqual(action.await_count, 5)
        icons: list[Any] = [
            mode_pixmaps(RuntimeMode.SLEEP),
            mode_pixmaps(RuntimeMode.SILENT),
            microphone_pixmaps(True, True),
        ]
        self.assertEqual(len({repr(icon) for icon in icons}), 3)
        icon: Any
        width: int
        height: int
        pixels: bytes

        for icon in icons:
            for width, height, pixels in icon:
                self.assertEqual(len(pixels), width * height * 4)


class ModeCliTests(unittest.TestCase):
    def test_mode_commands(self) -> None:
        arguments: list[str]
        for arguments in (
            ["mode"],
            ["mode", "active"],
            ["mode", "silent"],
            ["mode", "sleep"],
        ):
            with patch(
                "senko_client.senko_cli.invoke",
                new_callable=AsyncMock,
                return_value="sleep",
            ) as call:
                result: Result = CliRunner().invoke(app, arguments)
                self.assertEqual(result.exit_code, 0, result.output)
                call.assert_awaited_once_with(
                    "GetMode" if len(arguments) == 1 else "SetMode",
                    *arguments[1:],
                )

        self.assertNotEqual(
            CliRunner().invoke(app, ["mode", "invalid"]).exit_code, 0
        )
