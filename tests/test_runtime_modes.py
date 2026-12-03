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
from senko_client.ipc import DesktopIPC, DesktopService
from senko_client.senko_cli import app
from senko_client.tray import mode_pixmaps, microphone_pixmaps
from senko_client.tray_menu import TrayMenu
from senko_protocol.enum import RuntimeMode, MicrophoneActions


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(.001)


class RuntimeModesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.state: Any = patch.multiple(
            ModeState, mode=RuntimeMode.SLEEP, changed=asyncio.Event(),
            silent=False, requested=None, background_pending=0, publish=None,
        )
        self.state.start()
        self.addCleanup(self.state.stop)
        self.queues: Any = patch.multiple(
            Queues, audio_queue=asyncio.Queue(), text_analiz=asyncio.Queue(), tts_queue=asyncio.Queue(),
        )
        self.queues.start()
        self.addCleanup(self.queues.stop)

    async def test_sleep_wakes_on_background_but_active_is_preserved(self) -> None:
        self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
        ModeState.wake_for_background()
        self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
        self.assertTrue(ModeState.changed.is_set())
        ModeState.set(RuntimeMode.ACTIVE)
        ModeState.wake_for_background()
        self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)

    async def test_supervisor_releases_audio_workers_and_retains_background_results(self) -> None:
        running: set[str] = set()
        async def work(name: str) -> None:
            running.add(name)
            try:
                await asyncio.Event().wait()
            finally:
                running.remove(name)
        runtime: Any = SimpleNamespace(
            senko=SimpleNamespace(
                history=SimpleNamespace(load=AsyncMock()), update_content=AsyncMock(),
                live=lambda: work("llm"),
            ),
            voice=SimpleNamespace(
                tts_worker=lambda: work("tts"), speak=lambda: work("speak"), stop_talking=AsyncMock(),
            ), stt=None,
        )
        recognition: ModuleType = ModuleType("listener.whisper.stt")
        recognition.SpeechToText = lambda: SimpleNamespace(worker=lambda: work("stt"))
        with patch.dict(sys.modules, {"listener.whisper.stt": recognition}), patch.object(
            modes, "silent_tasks", new=lambda: work("todo"),
        ):
            supervisor: asyncio.Task[None] = asyncio.create_task(modes.supervise_modes(runtime))
            try:
                await until(lambda: runtime.senko.update_content.await_count == 1)
                self.assertEqual(running, set())
                self.assertIsNone(runtime.stt)
                ModeState.set(RuntimeMode.ACTIVE)
                await until(lambda: running == {"llm", "tts", "speak", "stt"})
                ModeState.set(RuntimeMode.SILENT)
                await until(lambda: running == {"llm", "todo"})
                self.assertIsNone(runtime.stt)
                ModeState.set(RuntimeMode.SLEEP)
                await until(lambda: not running)
                await Queues.text_analiz.put("[Background Codex Task Result]\nverified result")
                ModeState.wake_for_background()
                await until(lambda: running == {"llm", "todo"})
                self.assertIn("verified result", Queues.text_analiz.get_nowait())
                Queues.text_analiz.task_done()
                notices: list[str] = [call.args[1] for call in runtime.senko.update_content.call_args_list]
                self.assertEqual(notices, [f"Runtime mode changed to {value}." for value in ("sleep", "active", "silent", "sleep", "silent")])
            finally:
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)
            self.assertEqual(running, set())
            runtime.senko.history.load.assert_awaited_once()

    async def test_silent_initializes_store_waits_for_idle_and_does_not_repeat_unchanged_work(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / "todo.md"
            tools: Any = SimpleNamespace(CodexTool=SimpleNamespace(tasks={}))
            with patch.dict(sys.modules, {"tools": tools}):
                worker: asyncio.Task[None] = asyncio.create_task(modes.silent_tasks(path, .005))
                try:
                    await until(path.exists)
                    self.assertTrue(Queues.text_analiz.empty())
                    # No duplicate model calls for empty/completed/blocked work.
                    path.write_text("# Senko-San tasks\n\n## T-123456abcdef\n- description: Check result\n- status: completed\n- priority: normal\n- created: 2026-01-01T00:00:00+00:00\n- effort: unknown\n")
                    await asyncio.sleep(.02)
                    self.assertTrue(Queues.text_analiz.empty())
                    await Queues.text_analiz.put("existing turn")
                    path.write_text(path.read_text().replace("status: completed", "status: pending"))
                    await asyncio.sleep(.02)
                    self.assertEqual(Queues.text_analiz.qsize(), 1)
                    self.assertEqual(Queues.text_analiz.get_nowait(), "existing turn")
                    Queues.text_analiz.task_done()
                    message: str = await asyncio.wait_for(Queues.text_analiz.get(), 1)
                    self.assertIn(path.read_text(), message)
                    Queues.text_analiz.task_done()
                    await asyncio.sleep(.03)
                    self.assertTrue(Queues.text_analiz.empty())
                    path.write_text(path.read_text().replace("Check result", "Check another result"))
                    self.assertIn("another result", await asyncio.wait_for(Queues.text_analiz.get(), 1))
                    Queues.text_analiz.task_done()
                finally:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

    async def test_microphone_wakes_core_and_mode_releases_devices(self) -> None:
        microphone: Any = SimpleNamespace(
            status=False, active=False, push_to_talk=False,
            set_status=AsyncMock(), stop_streaming=AsyncMock(), toggle_push_to_talk=AsyncMock(),
        )
        connection: Any = SimpleNamespace(call=AsyncMock(return_value=["active"]))
        service: DesktopService = DesktopService(microphone, connection)
        # Exercise the D-Bus service implementation without transport decorators.
        await service.wake_core()
        connection.call.assert_awaited_once()
        self.assertEqual(connection.call.call_args.args[-1], ["active"])
        desktop: DesktopIPC = DesktopIPC.__new__(DesktopIPC)
        desktop.service = service
        desktop.mode = RuntimeMode.SLEEP
        desktop.mode_lock = asyncio.Lock()
        desktop.microphone = microphone
        desktop.player = SimpleNamespace(start=lambda: None, stop=AsyncMock(), interrupt=AsyncMock())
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

    async def test_runtime_tools_validate_and_request_transition_after_tool_output(self) -> None:
        package: ModuleType = ModuleType("tools")
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "core/src/tools")]
        with patch.dict(sys.modules, {"tools": package}):
            module: Any = importlib.import_module("tools.runtime")
            await module.RuntimeTool.set_mode("silent")
            self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
            self.assertEqual(ModeState.requested, RuntimeMode.SILENT)
            with self.assertRaises(ValueError):
                await module.RuntimeTool.set_mode("invalid")
            self.assertEqual(await module.RuntimeTool.get_mode(), "sleep")
            self.assertIn("runtime_set_mode", module.Tool.tools)

    async def test_tray_menu_actions_and_nested_wire_layout(self) -> None:
        action: AsyncMock = AsyncMock()
        menu: TrayMenu = TrayMenu(action)
        layout: list[Any] = menu.layout(0, -1, [])
        self.assertEqual([child.value[0] for child in layout[2]], [1, 4])
        runtime_submenu: Any = layout[2][1].value
        self.assertEqual([child.value[0] for child in runtime_submenu[2]], [5, 6, 7])
        Variant("(ia{sv}av)", layout)
        member: str
        value: str
        for member, value in menu.actions.values():
            await menu.action(member, value)
        self.assertEqual(action.await_count, 5)
        icons: list[Any] = [mode_pixmaps(RuntimeMode.SLEEP), mode_pixmaps(RuntimeMode.SILENT), microphone_pixmaps(True, True)]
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
        for arguments in (["mode"], ["mode", "active"], ["mode", "silent"], ["mode", "sleep"]):
            with patch("senko_client.senko_cli.invoke", new_callable=AsyncMock, return_value="sleep") as call:
                result: Result = CliRunner().invoke(app, arguments)
                self.assertEqual(result.exit_code, 0, result.output)
                call.assert_awaited_once_with("GetMode" if len(arguments) == 1 else "SetMode", *arguments[1:])
        self.assertNotEqual(CliRunner().invoke(app, ["mode", "invalid"]).exit_code, 0)
