# Перевіряємо взаємодію служб і відновлення з’єднання на справжній шині
# D-Bus.

"""Native D-Bus integration with production interfaces and generated policy."""

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import signal
import secrets
import sys
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError
from dbus_fast.service import method, signal as dbus_signal
import numpy as np
import sounddevice as sd

from audio.input import Microphone
from core.components.events import Events as CoreEvents
from core.ipc import CoreIPC
from senko_client.ipc import DesktopIPC
from senko_client.components import Queues
from senko_protocol.dbus import (
    BusClient,
    OperationService,
    Setup,
    CORE_NAME,
    CORE_PATH,
    CORE_INTERFACE,
    DESKTOP_PATH,
    DESKTOP_INTERFACE,
    MAX_PAYLOAD_SIZE,
    desktop_name,
    request_name,
    checked_call,
)
from senko_protocol.enum import MicrophoneActions, RuntimeMode
from core.components.mode import ModeState
from senko_protocol.event import AsyncEvent
from senko_protocol.lifecycle import run_until_stopped
from dbus_support import PrivateDaemon


class TestService(OperationService):
    def __init__(self) -> None:
        super().__init__(CORE_INTERFACE)
        self.started: asyncio.Event = asyncio.Event()
        self.cancelled: asyncio.Event = asyncio.Event()
        self.release: asyncio.Event = asyncio.Event()

    @method()
    async def Echo(self, operation: 's', deadline_ms: 'u', data: 'ay') -> 'ay':
        async def work() -> bytes:
            if len(data) > MAX_PAYLOAD_SIZE:
                raise DBusError(
                    "org.senko.Error.TooLarge",
                    "Application payload exceeds 16 MiB",
                )
            await asyncio.sleep(0)
            return data

        return await self.perform(operation, deadline_ms, work)

    @method()
    async def Slow(self, operation: 's', deadline_ms: 'u') -> 's':
        async def work() -> str:
            self.started.set()
            try:
                await self.release.wait()
                return "done"
            finally:
                await asyncio.sleep(0.01)
                self.cancelled.set()

        return await self.perform(operation, deadline_ms, work)

    @method()
    def VariantEcho(self, value: 'v') -> 'v':
        return value

    @dbus_signal()
    def AudioOutput(self, data: bytes) -> 'ay':
        return data


class DbusIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.addCleanup(setattr, ModeState, "mode", RuntimeMode.SLEEP)
        self.addCleanup(setattr, ModeState, "changed", asyncio.Event())
        self.daemon: PrivateDaemon = PrivateDaemon()
        self.clients: list[BusClient] = []
        self.errors: list[dict[str, Any]] = []
        self.loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
        self.loop.set_exception_handler(self.on_error)
        self.addCleanup(self.loop.set_exception_handler, None)
        self.addAsyncCleanup(self.cleanup)
        await self.daemon.start()

    def on_error(
        self, loop: asyncio.AbstractEventLoop, context: dict[str, Any]
    ) -> None:
        self.errors.append(context)

    async def cleanup(self) -> None:
        for client in reversed(self.clients):
            await client.stop()
        await self.daemon.close()
        await asyncio.sleep(0)
        self.assertEqual(self.errors, [], self.errors)

    async def connect(
        self,
        setup: Setup | None = None,
        cleanup: Callable[[], Any] | None = None,
    ) -> BusClient:
        client: BusClient = BusClient(setup, cleanup, path=self.daemon.socket)
        self.clients.append(client)
        client.start()
        await client.wait_ready(5)
        return client

    async def provide(self) -> tuple[BusClient, TestService]:
        service: TestService = TestService()

        async def setup(bus: MessageBus) -> None:
            bus.export(CORE_PATH, service)
            await request_name(bus, CORE_NAME)

        return await self.connect(setup, service.close), service

    @staticmethod
    async def call(
        client: BusClient,
        member: str,
        data: bytes | None = None,
        *,
        timeout: float = 10,
    ) -> list[Any]:
        return await client.call(
            CORE_NAME,
            CORE_PATH,
            CORE_INTERFACE,
            member,
            "ay" if data is not None else "",
            [data] if data is not None else [],
            timeout=timeout,
            cancellable=True,
        )

    async def active_core(self) -> CoreIPC:
        core: CoreIPC = CoreIPC()
        core.connection = BusClient(
            core.setup, core.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(core.close)
        core.start()
        await core.connection.wait_ready(5)
        await core.connection.call(
            CORE_NAME, CORE_PATH, CORE_INTERFACE, "SetMode", "s", ["active"]
        )
        return core

    async def desktop(self, *, active: bool = False) -> DesktopIPC:
        Microphone.singleton = None
        microphone: Microphone = Microphone()
        self.addCleanup(setattr, Microphone, "singleton", None)
        desktop: DesktopIPC = DesktopIPC(microphone)
        desktop.connection = BusClient(
            desktop.setup, desktop.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(desktop.stop)
        self.addAsyncCleanup(microphone.stop_streaming)
        desktop.connection.start()
        await desktop.connection.wait_ready(5)

        if active:
            desktop.mode = RuntimeMode.ACTIVE
            assert desktop.service is not None
            desktop.service.mode = RuntimeMode.ACTIVE
        return desktop

    async def test_modes_reject_input_in_sleep_and_silent_and_microphone_wakes_active(
        self,
    ) -> None:
        core: CoreIPC = CoreIPC()
        core.connection = BusClient(
            core.setup, core.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(core.close)
        core.start()
        await core.connection.wait_ready(5)
        desktop: DesktopIPC = await self.desktop()
        desktop.mode_worker = asyncio.create_task(desktop.watch_mode())
        client: BusClient = await self.connect()
        self.assertEqual(
            await client.call(CORE_NAME, CORE_PATH, CORE_INTERFACE, "GetMode"),
            ["sleep"],
        )
        statuses: list[tuple[str, str]] = []
        from senko_client.components import Events as DesktopEvents

        async def receive_status(activity: str, goal: str) -> None:
            statuses.append((activity, goal))

        DesktopEvents.on_work_status.subscribe(receive_status)
        self.addCleanup(
            DesktopEvents.on_work_status.unsubscribe, receive_status
        )
        ModeState.set_work("tool:terminal_execute", "T-123: Verify tray")
        self.assertEqual(
            await client.call(
                CORE_NAME, CORE_PATH, CORE_INTERFACE, "GetWorkStatus"
            ),
            ["tool:terminal_execute", "T-123: Verify tray"],
        )

        async with asyncio.timeout(2):
            while (
                "tool:terminal_execute",
                "T-123: Verify tray",
            ) not in statuses:
                await asyncio.sleep(0.001)

        mode: str
        for mode in ("silent", "sleep"):
            await client.call(
                CORE_NAME, CORE_PATH, CORE_INTERFACE, "SetMode", "s", [mode]
            )
            async with asyncio.timeout(2):
                while desktop.mode.value != mode:
                    await asyncio.sleep(0.005)

            with self.assertRaises(DBusError):
                await client.call(
                    CORE_NAME,
                    CORE_PATH,
                    CORE_INTERFACE,
                    "SubmitText",
                    "s",
                    ["hello"],
                    cancellable=True,
                )
            with self.assertRaises(DBusError):
                await client.call(
                    CORE_NAME,
                    CORE_PATH,
                    CORE_INTERFACE,
                    "SubmitAudio",
                    "ay",
                    [b""],
                    cancellable=True,
                )

        with self.assertRaises(DBusError):
            await client.call(
                CORE_NAME,
                CORE_PATH,
                CORE_INTERFACE,
                "SetMode",
                "s",
                ["invalid"],
            )
        with (
            patch("audio.input.sd.InputStream"),
            patch("audio.output.sd.stop"),
        ):
            await client.call(
                desktop_name(),
                DESKTOP_PATH,
                DESKTOP_INTERFACE,
                "SetMicrophone",
                "s",
                ["on"],
                cancellable=True,
            )
            async with asyncio.timeout(2):
                while desktop.mode != RuntimeMode.ACTIVE:
                    await asyncio.sleep(0.005)

            self.assertEqual(
                await client.call(
                    CORE_NAME, CORE_PATH, CORE_INTERFACE, "GetMode"
                ),
                ["active"],
            )
            self.assertTrue(desktop.microphone.status)
            await client.call(
                CORE_NAME, CORE_PATH, CORE_INTERFACE, "SetMode", "s", ["sleep"]
            )

            async with asyncio.timeout(2):
                while (
                    desktop.mode != RuntimeMode.SLEEP
                    or desktop.microphone.status
                ):
                    await asyncio.sleep(0.005)

            self.assertIsNone(desktop.microphone.stream)
            self.assertIsNone(desktop.player.playing)

    async def test_push_to_talk_mode_change_flushes_once_then_waits_for_playback(
        self,
    ) -> None:
        from core.components.queues import Queues as CoreQueues

        generated: asyncio.Event = asyncio.Event()
        core: CoreIPC = CoreIPC(generated.wait)
        core.connection = BusClient(
            core.setup, core.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(core.close)
        core.start()
        await core.connection.wait_ready(5)
        ModeState.set(RuntimeMode.ACTIVE)
        desktop: DesktopIPC = await self.desktop(active=True)
        desktop.mode_worker = asyncio.create_task(desktop.watch_mode())
        client: BusClient = await self.connect()
        input_queue: asyncio.Queue[Any] = asyncio.Queue()
        playback_queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()

        async def record() -> None:
            await asyncio.Event().wait()

        with (
            patch.object(
                desktop.microphone, "create_stream", side_effect=record
            ),
            patch.object(
                CoreQueues,
                "audio_queue",
                input_queue,
            ),
            patch.object(Queues, "audio_queue", playback_queue),
            patch("audio.output.sd.stop"),
        ):
            await client.call(
                desktop_name(),
                DESKTOP_PATH,
                DESKTOP_INTERFACE,
                "TogglePushToTalk",
                cancellable=True,
            )
            desktop.microphone.sound_buffer_control(
                np.ones((1600, 1), dtype=np.float32)
            )
            playback_queue.put_nowait(("reply", b"audio"))
            self.assertEqual(
                await client.call(
                    CORE_NAME,
                    CORE_PATH,
                    CORE_INTERFACE,
                    "SetMode",
                    "s",
                    ["silent"],
                ),
                ["silent"],
            )
            self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
            self.assertFalse(desktop.microphone.push_to_talk)
            self.assertFalse(desktop.microphone.status)
            self.assertEqual(input_queue.qsize(), 1)
            self.assertEqual((await input_queue.get()).size, 1600)
            input_queue.task_done()
            self.assertEqual(
                await client.call(
                    desktop_name(),
                    DESKTOP_PATH,
                    DESKTOP_INTERFACE,
                    "FinishPushToTalk",
                ),
                [False],
            )
            generated.set()
            await asyncio.sleep(0.02)
            self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
            playback_queue.get_nowait()
            playback_queue.task_done()

            async with asyncio.timeout(2):
                while (
                    ModeState.mode != RuntimeMode.SILENT
                    or desktop.mode != RuntimeMode.SILENT
                ):
                    await asyncio.sleep(0.005)

            self.assertTrue(input_queue.empty())

    async def test_exact_16_mib_binary_concurrent_requests_and_variants(
        self,
    ) -> None:
        _, service = await self.provide()
        client: BusClient = await self.connect()
        payload: bytes = bytes(range(256)) * (MAX_PAYLOAD_SIZE // 256)
        self.assertEqual(await self.call(client, "Echo", payload), [payload])

        with self.assertRaises(DBusError) as error:
            await self.call(client, "Echo", payload + b"x")
        self.assertEqual(error.exception.type, "org.senko.Error.TooLarge")
        replies: list[list[Any]] = await asyncio.gather(
            *(self.call(client, "Echo", bytes([index])) for index in range(50))
        )
        self.assertEqual(replies, [[bytes([index])] for index in range(50)])
        value: Variant = Variant(
            "a{sv}",
            {
                "binary": Variant("ay", b"\x00\xff"),
                "values": Variant("ai", [1, 2]),
            },
        )
        self.assertEqual(
            await client.call(
                CORE_NAME,
                CORE_PATH,
                CORE_INTERFACE,
                "VariantEcho",
                "v",
                [value],
            ),
            [value],
        )
        self.assertEqual(service.operations, {})

    async def test_invalid_timeouts_do_not_retain_the_caller(self) -> None:
        await self.provide()
        client: BusClient = await self.connect()
        for timeout in (float("nan"), float("inf"), -1.0, 0.0, 300.001):
            with self.assertRaises(ValueError):
                await self.call(client, "Echo", b"test", timeout=timeout)
            self.assertEqual(client._calls, set())

        self.assertEqual(await self.call(client, "Echo", b"valid"), [b"valid"])

    async def test_direct_cli_subprocess_without_core_and_shared_uid_permissions(
        self,
    ) -> None:
        await self.desktop()
        process: asyncio.subprocess.Process = (
            await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "senko_client.senko_cli",
                "microphone",
                "off",
                env={
                    **os.environ,
                    "SENKO_SOCKET_PATH": str(self.daemon.socket),
                },
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        )
        stdout: bytes
        stderr: bytes
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        self.assertEqual(process.returncode, 0, stderr.decode())
        self.assertIn(b"Microphone: off", stdout)
        cli: BusClient = await self.connect()
        self.assertEqual(
            await cli.call(
                desktop_name(),
                DESKTOP_PATH,
                DESKTOP_INTERFACE,
                "GetMicrophone",
            ),
            [False, False],
        )

    async def test_push_to_talk_over_dbus_restores_disabled_microphone(
        self,
    ) -> None:
        await self.active_core()
        desktop: DesktopIPC = await self.desktop(active=True)
        client: BusClient = await self.connect()

        with patch("audio.input.sd.InputStream"):
            self.assertEqual(
                await client.call(
                    desktop_name(),
                    DESKTOP_PATH,
                    DESKTOP_INTERFACE,
                    "TogglePushToTalk",
                    cancellable=True,
                ),
                [True, True, True],
            )
            self.assertEqual(
                await client.call(
                    desktop_name(),
                    DESKTOP_PATH,
                    DESKTOP_INTERFACE,
                    "TogglePushToTalk",
                    cancellable=True,
                ),
                [False, False, False],
            )

        self.assertFalse(desktop.microphone.push_to_talk)

    async def test_microphone_multiple_subscribers_actual_state_and_idempotence(
        self,
    ) -> None:
        await self.active_core()
        desktop: DesktopIPC = await self.desktop(active=True)
        queues: list[asyncio.Queue[list[bool]]] = [
            asyncio.Queue(),
            asyncio.Queue(),
        ]

        for queue in queues:

            async def subscribe(
                bus: MessageBus, target: asyncio.Queue[list[bool]] = queue
            ) -> None:
                node: str = f'<node><interface name="{DESKTOP_INTERFACE}"><signal name="MicrophoneChanged"><arg type="b"/><arg type="b"/></signal></interface></node>'
                interface: Any = bus.get_proxy_object(
                    desktop_name(), DESKTOP_PATH, node
                ).get_interface(DESKTOP_INTERFACE)

                def changed(enabled: bool, active: bool) -> None:
                    target.put_nowait([enabled, active])

                interface.on_microphone_changed(changed)
                # Чекаємо на відповідь у цьому самому з’єднанні, щоб до
                # сигналу готовності правило підписки вже діяло.
                await checked_call(
                    bus,
                    Message(
                        destination="org.freedesktop.DBus",
                        path="/org/freedesktop/DBus",
                        interface="org.freedesktop.DBus",
                        member="GetId",
                    ),
                )

            await self.connect(subscribe)

        client: BusClient = await self.connect()

        async def change(action: str) -> list[Any]:
            return await client.call(
                desktop_name(),
                DESKTOP_PATH,
                DESKTOP_INTERFACE,
                "SetMicrophone",
                "s",
                [action],
                cancellable=True,
            )

        with patch(
            "audio.input.sd.InputStream",
            side_effect=sd.PortAudioError("offline"),
        ):
            self.assertEqual(await change("on"), [True, False])
            for queue in queues:
                self.assertEqual(
                    await asyncio.wait_for(queue.get(), 2), [True, False]
                )

            await change("on")
            self.assertTrue(all(queue.empty() for queue in queues))
            await change("off")

            for queue in queues:
                self.assertEqual(
                    await asyncio.wait_for(queue.get(), 2), [False, False]
                )

        with patch("audio.input.sd.InputStream") as factory:
            await change("on")
            for queue in queues:
                async with asyncio.timeout(2):
                    while not (await queue.get())[1]:
                        pass

            self.assertEqual(
                await client.call(
                    desktop_name(),
                    DESKTOP_PATH,
                    DESKTOP_INTERFACE,
                    "GetMicrophone",
                ),
                [True, True],
            )
            await change("switch")
            for queue in queues:
                async with asyncio.timeout(2):
                    while (await queue.get())[0]:
                        pass

            factory.return_value.__exit__.assert_called_once()

        with self.assertRaises(DBusError) as invalid:
            await change("invalid")
        self.assertEqual(
            invalid.exception.type, "org.senko.Error.InvalidArgument"
        )
        self.assertFalse(desktop.microphone.status)

    async def test_cli_send_enqueues_text_on_core_without_desktop(
        self,
    ) -> None:
        from core.components.queues import Queues as CoreQueues

        core: CoreIPC = CoreIPC()
        core.connection = BusClient(
            core.setup, core.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(core.close)
        core.start()
        await core.connection.wait_ready(5)
        ModeState.set(RuntimeMode.ACTIVE)
        queue: asyncio.Queue[str] = asyncio.Queue()
        text: str = 'Привіт! Поясни "цей текст".\nДругий рядок.'

        with patch.object(CoreQueues, "text_analiz", queue):
            process: asyncio.subprocess.Process = (
                await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "senko_client.senko_cli",
                    "send",
                    text,
                    env={
                        **os.environ,
                        "SENKO_SOCKET_PATH": str(self.daemon.socket),
                    },
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            )
            stdout: bytes
            stderr: bytes
            stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
            self.assertEqual(process.returncode, 0, stderr.decode())
            self.assertIn(b"Text sent", stdout)
            from core import meter

            submitted: meter.Input = await asyncio.wait_for(queue.get(), 2)
            self.assertEqual(submitted, text)
            self.assertEqual(submitted.trace.reply_to, desktop_name())
            client: BusClient = await self.connect()

            for invalid in ("", " \n", "я" * (MAX_PAYLOAD_SIZE // 2 + 1)):
                with self.assertRaises(DBusError):
                    await client.call(
                        CORE_NAME,
                        CORE_PATH,
                        CORE_INTERFACE,
                        "SubmitText",
                        "s",
                        [invalid],
                        cancellable=True,
                    )

            self.assertTrue(queue.empty())

    async def test_actual_core_audio_adapter_full_output_and_bidirectional_rpc(
        self,
    ) -> None:
        core: CoreIPC = CoreIPC()
        core.connection = BusClient(
            core.setup, core.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(core.close)
        core.start()
        await core.connection.wait_ready(5)
        ModeState.set(RuntimeMode.ACTIVE)
        desktop: DesktopIPC = await self.desktop(active=True)
        client: BusClient = await self.connect()
        self.assertEqual(
            await client.call(CORE_NAME, CORE_PATH, CORE_INTERFACE, "Status"),
            ["ready"],
        )
        self.assertEqual(
            await core.set_microphone(MicrophoneActions.OFF),
            {"enabled": False, "active": False},
        )
        received: asyncio.Queue[np.ndarray] = asyncio.Queue()
        event: AsyncEvent[[np.ndarray]] = AsyncEvent()
        event.subscribe(received.put)

        with patch.object(CoreEvents, "on_audio_receiving", event):
            data: bytes = np.array([0.0, -0.5, 1.0], dtype="<f4").tobytes()
            await desktop.connection.call(
                CORE_NAME,
                CORE_PATH,
                CORE_INTERFACE,
                "SubmitAudio",
                "ay",
                [data],
                cancellable=True,
            )
            recording: np.ndarray = await received.get()
            self.assertEqual(recording.trace.reply_to, desktop_name())
            np.testing.assert_array_equal(
                recording, np.frombuffer(data, dtype="<f4")
            )

            for invalid in (b"abc", b"\x00" * (10 * 1024 * 1024 + 4)):
                with self.assertRaises(DBusError) as error:
                    await desktop.connection.call(
                        CORE_NAME,
                        CORE_PATH,
                        CORE_INTERFACE,
                        "SubmitAudio",
                        "ay",
                        [invalid],
                        cancellable=True,
                    )
                self.assertEqual(
                    error.exception.type, "org.senko.Error.InvalidAudio"
                )

        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        with patch.object(Queues, "audio_queue", queue):
            output: bytes = b"\x00\xff" * (MAX_PAYLOAD_SIZE // 2)
            await CoreEvents.on_give_audio.emit("reply", output)
            self.assertEqual(
                await asyncio.wait_for(queue.get(), 5), ("reply", output)
            )

            with self.assertRaises(ValueError):
                await core.send_audio_answer("reply", output + b"x")

    async def test_queued_replies_keep_their_own_desktop(self) -> None:
        from core import meter
        from senko import NewMessage
        from senko_protocol.pcm import Packet

        core: CoreIPC = await self.active_core()
        first: str = desktop_name(901)
        second: str = desktop_name(902)
        voice: meter.ResponseId = meter.ResponseId(
            meter.Trace("voice", reply_to=first)
        )
        text: meter.ResponseId = meter.ResponseId(
            meter.Trace("text", reply_to=second)
        )

        with (
            patch.object(
                core.connection, "desktops", return_value=[first, second]
            ),
            patch.object(
                core.connection,
                "call",
            ) as call,
            patch.object(core.connection, "send_signal") as send,
        ):
            await core.send_audio_answer(text, b"private")
            send.assert_awaited_once_with(
                second, "AudioOutput", "say", [str(text), b"private"]
            )
            await core.send_pcm(
                Packet(voice, "one", NewMessage.generation, 0, "start")
            )
            self.assertEqual(call.await_args.args[0], first)
            background: meter.ResponseId = meter.ResponseId(
                meter.Trace("background")
            )

            await core.send_response_started(background)
            await core.send_audio_answer(background, b"ambiguous")
            send.assert_awaited_once()

            with self.assertRaises(ConnectionError):
                await core.send_pcm(
                    Packet(
                        background, "two", NewMessage.generation, 0, "start"
                    )
                )
            call.assert_awaited_once()

    async def test_pcm_stream_and_interrupt_reach_both_ends(self) -> None:
        from senko import NewMessage
        from senko_protocol.pcm import Packet

        core: CoreIPC = await self.active_core()
        desktop: DesktopIPC = await self.desktop(active=True)
        client: BusClient = await self.connect()
        generation: int = NewMessage.generation

        with (
            patch.object(Queues, "audio_queue", asyncio.Queue()),
            patch("audio.output.sd.stop"),
            patch.object(
                CoreEvents.on_interrupt,
                "emit",
                new_callable=AsyncMock,
            ) as interrupt,
        ):
            from core import meter

            response: meter.ResponseId = meter.ResponseId(
                meter.Trace("voice", reply_to=desktop_name())
            )
            with patch.dict(os.environ, {"SENKO_DESKTOP_UID": "99999"}):
                await core.send_pcm(
                    Packet(response, "one", generation, 0, "start")
                )
                await core.send_pcm(
                    Packet(response, "one", generation, 1, "chunk", b"12")
                )

            assert desktop.player.pcm
            self.assertEqual(len(desktop.player.pcm.blocks), 1)
            await client.call(
                desktop_name(), DESKTOP_PATH, DESKTOP_INTERFACE, "Interrupt"
            )
            interrupt.assert_awaited_once()
            self.assertIsNone(desktop.player.pcm)
            await asyncio.wait_for(Queues.audio_queue.join(), 1)

            with self.assertRaises(DBusError):
                await core.send_pcm(
                    Packet(response, "one", generation, 2, "chunk", b"34")
                )

    async def test_desktop_interrupt_rejects_late_audio_and_accepts_new_response(
        self,
    ) -> None:
        core: CoreIPC = CoreIPC()
        core.connection = BusClient(
            core.setup, core.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(core.close)
        core.start()
        await core.connection.wait_ready(5)
        ModeState.set(RuntimeMode.ACTIVE)
        desktop: DesktopIPC = await self.desktop(active=True)
        client: BusClient = await self.connect()
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()

        with (
            patch.object(Queues, "audio_queue", queue),
            patch("audio.output.sd.stop") as stop,
        ):
            await core.send_response_started("interrupted-before-audio")
            async with asyncio.timeout(2):
                while (
                    "interrupted-before-audio"
                    not in desktop.player.response_ids
                ):
                    await asyncio.sleep(0.005)

            await client.call(
                desktop_name(), DESKTOP_PATH, DESKTOP_INTERFACE, "Interrupt"
            )
            stop.assert_called_once()
            await core.send_audio_answer("interrupted-before-audio", b"late")
            await core.send_audio_answer("next-response", b"new")
            self.assertEqual(
                await asyncio.wait_for(queue.get(), 2),
                ("next-response", b"new"),
            )
            self.assertTrue(queue.empty())

    async def test_remote_cancellation_timeout_and_deadline(self) -> None:
        _, service = await self.provide()
        client: BusClient = await self.connect()
        request: asyncio.Task[list[Any]] = asyncio.create_task(
            self.call(client, "Slow")
        )

        await asyncio.wait_for(service.started.wait(), 2)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request

        self.assertTrue(service.cancelled.is_set())
        self.assertFalse(service.operations)
        service.started.clear()
        service.cancelled.clear()

        with self.assertRaises((TimeoutError, DBusError)):
            await self.call(client, "Slow", timeout=0.1)
        await asyncio.wait_for(service.cancelled.wait(), 2)
        self.assertFalse(service.operations)
        # Навіть для прямого виклику D-Bus без явного скасування сервер
        # обмежує час роботи незалежно від локального тайм-ауту.
        service.started.clear()
        service.cancelled.clear()
        assert client.bus is not None

        with self.assertRaises(DBusError) as deadline:
            await checked_call(
                client.bus,
                Message(
                    destination=CORE_NAME,
                    path=CORE_PATH,
                    interface=CORE_INTERFACE,
                    member="Slow",
                    signature="su",
                    body=[secrets.token_hex(32), 30],
                ),
            )
        self.assertEqual(deadline.exception.type, "org.senko.Error.Timeout")
        self.assertTrue(service.cancelled.is_set())

    async def test_callee_and_caller_shutdown_cancel_pending_work(
        self,
    ) -> None:
        provider: BusClient
        service: TestService
        provider, service = await self.provide()
        client: BusClient = await self.connect()
        request: asyncio.Task[list[Any]] = asyncio.create_task(
            self.call(client, "Slow")
        )

        await asyncio.wait_for(service.started.wait(), 2)
        await client.stop()
        with self.assertRaises(asyncio.CancelledError):
            await request

        self.assertTrue(service.cancelled.is_set())
        client = await self.connect()
        service.started.clear()
        service.cancelled.clear()
        request = asyncio.create_task(self.call(client, "Slow"))

        await asyncio.wait_for(service.started.wait(), 2)
        await provider.stop()
        with self.assertRaises(DBusError):
            await asyncio.wait_for(request, 2)

        self.assertTrue(service.cancelled.is_set())

    async def test_duplicate_capabilities_and_repeated_cancellation_preserve_cleanup(
        self,
    ) -> None:
        _, service = await self.provide()
        client: BusClient = await self.connect()
        assert client.bus is not None
        capability: str = secrets.token_hex(32)

        def invocation(operation: str) -> Message:
            return Message(
                destination=CORE_NAME,
                path=CORE_PATH,
                interface=CORE_INTERFACE,
                member="Slow",
                signature="su",
                body=[operation, 5000],
            )

        request: asyncio.Task[list[Any]] = asyncio.create_task(
            checked_call(client.bus, invocation(capability))
        )

        await asyncio.wait_for(service.started.wait(), 2)
        for invalid in (capability, "invalid"):
            with self.assertRaises(DBusError) as error:
                await checked_call(client.bus, invocation(invalid))
            self.assertEqual(
                error.exception.type, "org.senko.Error.InvalidOperation"
            )

        def cancellation() -> Message:
            return Message(
                destination=CORE_NAME,
                path=CORE_PATH,
                interface=CORE_INTERFACE,
                member="Cancel",
                signature="s",
                body=[capability],
            )

        replies: list[list[Any]] = await asyncio.gather(
            *(checked_call(client.bus, cancellation()) for _ in range(2))
        )
        self.assertEqual(replies, [[True], [True]])
        self.assertTrue(service.cancelled.is_set())

        with self.assertRaises(DBusError) as cancelled:
            await request
        self.assertEqual(cancelled.exception.type, "org.senko.Error.Cancelled")
        self.assertEqual(
            await checked_call(client.bus, cancellation()), [False]
        )
        self.assertEqual(service.operations, {})

    async def test_bus_loss_fails_pending_calls_and_cancels_remote_work(
        self,
    ) -> None:
        _, service = await self.provide()
        client: BusClient = await self.connect()
        request: asyncio.Task[list[Any]] = asyncio.create_task(
            self.call(client, "Slow")
        )

        await asyncio.wait_for(service.started.wait(), 2)
        await self.daemon.stop()
        with self.assertRaises((EOFError, OSError, DBusError)):
            await asyncio.wait_for(request, 2)

        await asyncio.wait_for(service.cancelled.wait(), 2)
        with self.assertRaises(ConnectionError):
            await self.call(client, "Echo", b"offline")

    async def test_initial_retry_and_offline_shutdown(self) -> None:
        await self.daemon.stop()
        client: BusClient = BusClient(path=self.daemon.socket)
        self.clients.append(client)
        client.start()

        with self.assertRaises(TimeoutError):
            await client.wait_ready(0.05)
        await self.daemon.start()
        await client.wait_ready(5)
        await self.daemon.stop()
        await asyncio.sleep(0.02)
        await client.stop()
        await client.stop()
        self.assertIsNone(client.bus)
        self.assertFalse(client.ready.is_set())

    async def test_registration_and_subscription_recovery_after_restart(
        self,
    ) -> None:
        core: CoreIPC = CoreIPC()
        core.connection = BusClient(
            core.setup, core.cleanup, path=self.daemon.socket
        )
        self.addAsyncCleanup(core.close)
        core.start()
        await core.connection.wait_ready(5)
        ModeState.set(RuntimeMode.ACTIVE)
        desktop: DesktopIPC = await self.desktop(active=True)
        # Перевіряємо реальне відновлення підписки на режим без
        # відкриття аудіопристроїв.
        start_patch: Any = patch.object(desktop.player, "start")
        microphone_patch: Any = patch.object(
            desktop.microphone, "set_status", new_callable=AsyncMock
        )
        start_patch.start()
        microphone_patch.start()
        self.addCleanup(start_patch.stop)
        self.addCleanup(microphone_patch.stop)
        desktop.mode_worker = asyncio.create_task(desktop.watch_mode())
        client: BusClient = await self.connect()
        old: MessageBus | None = core.connection.bus

        await self.daemon.stop()
        async with asyncio.timeout(2):
            while (
                core.connection.ready.is_set()
                or desktop.connection.ready.is_set()
                or client.ready.is_set()
            ):
                await asyncio.sleep(0.005)

        await self.daemon.start()
        await asyncio.gather(
            *(
                connection.wait_ready(5)
                for connection in (core.connection, desktop.connection, client)
            )
        )
        self.assertIsNot(old, core.connection.bus)
        self.assertEqual(
            await client.call(CORE_NAME, CORE_PATH, CORE_INTERFACE, "Status"),
            ["ready"],
        )

        async with asyncio.timeout(2):
            while desktop.mode != RuntimeMode.ACTIVE:
                await asyncio.sleep(0.005)

        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        with patch.object(Queues, "audio_queue", queue):
            await core.send_audio_answer("recovery", b"recovered")
            self.assertEqual(
                await asyncio.wait_for(queue.get(), 2),
                ("recovery", b"recovered"),
            )

        self.assertEqual(
            await client.call(
                desktop_name(),
                DESKTOP_PATH,
                DESKTOP_INTERFACE,
                "GetMicrophone",
            ),
            [False, False],
        )

    async def test_owner_replacement_duplicate_name_and_missing_procedure(
        self,
    ) -> None:
        provider, _ = await self.provide()
        client: BusClient = await self.connect()
        with self.assertRaises(DBusError):
            await client.call(CORE_NAME, CORE_PATH, CORE_INTERFACE, "Unknown")

        async def duplicate(bus: MessageBus) -> None:
            await request_name(bus, CORE_NAME)

        with self.assertRaises(RuntimeError):
            await self.connect(duplicate)

        await provider.stop()
        await self.provide()
        self.assertEqual(
            await self.call(client, "Echo", b"new provider"), [b"new provider"]
        )

    async def test_daemon_acl_rejects_other_uid_names_and_management(
        self,
    ) -> None:
        await self.provide()
        client: BusClient = await self.connect()
        assert client.bus is not None

        with self.assertRaises(DBusError):
            await request_name(client.bus, desktop_name(os.getuid() + 1))
        # Керування між різними UID перевіряється окремо в просторі імен
        # без root. Тут адресат має існувати для перевірки прав на
        # інтерфейс.
        for name, interface, member in (
            (CORE_NAME, "org.senko.Forbidden1", "Forbidden"),
            (
                "org.freedesktop.DBus",
                "org.freedesktop.DBus.Monitoring",
                "BecomeMonitor",
            ),
        ):
            with self.assertRaises(DBusError) as error:
                await client.call(name, DESKTOP_PATH, interface, member)
            self.assertEqual(
                error.exception.type, "org.freedesktop.DBus.Error.AccessDenied"
            )

    async def test_no_tcp_listeners_graceful_stop_and_immediate_stop(
        self,
    ) -> None:
        client: BusClient = await self.connect()
        assert self.daemon.process is not None
        inodes: set[str] = set()

        for pid in (os.getpid(), self.daemon.process.pid):
            for fd in Path(f"/proc/{pid}/fd").iterdir():
                try:
                    target: str = os.readlink(fd)
                except FileNotFoundError:
                    continue

                if target.startswith("socket:["):
                    inodes.add(target[8:-1])

        for table in ("tcp", "tcp6"):
            for line in (
                Path(f"/proc/net/{table}").read_text().splitlines()[1:]
            ):
                fields: list[str] = line.split()
                self.assertFalse(
                    fields[3] == "0A" and fields[9] in inodes, line
                )

        await client.stop()
        immediate: BusClient = BusClient(path=self.daemon.socket)
        immediate.start()
        await immediate.stop()
        self.assertFalse(immediate.ready.is_set())

        with self.assertRaises(ConnectionError):
            await self.call(client, "Echo", b"stopped")


class SignalLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_signals_wait_for_worker_cleanup(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers: dict[signal.Signals, Callable[[], None]] = {}
            cleaned: asyncio.Event = asyncio.Event()
            loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()

            async def worker() -> None:
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0)
                    cleaned.set()

            with (
                patch.object(
                    loop,
                    "add_signal_handler",
                    side_effect=handlers.__setitem__,
                ),
                patch.object(loop, "remove_signal_handler"),
            ):
                task: asyncio.Task[None] = asyncio.create_task(
                    run_until_stopped(worker)
                )
                await asyncio.sleep(0)
                handlers[signum]()
                await asyncio.wait_for(task, 1)

            self.assertTrue(cleaned.is_set())
