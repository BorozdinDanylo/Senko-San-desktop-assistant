# Desktop приймає команди через D-Bus і стежить за станом Core.

"""UID-scoped Desktop D-Bus service and local audio/event adapters."""

import asyncio
import logging
from typing import Any

from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError
from dbus_fast.service import method, signal

from audio import Microphone
from audio.output import Player
from senko_client.components import Events
from senko_protocol.const import MAX_AUDIO_SIZE
from senko_protocol.pcm import RATE, CHANNELS, Packet
from senko_protocol.dbus import (
    BusClient,
    OperationService,
    CORE_NAME,
    CORE_PATH,
    CORE_INTERFACE,
    DESKTOP_PATH,
    DESKTOP_INTERFACE,
    MAX_PAYLOAD_SIZE,
    desktop_name,
    request_name,
)
from senko_protocol.enum import MicrophoneActions, RuntimeMode
from senko_protocol.typing import AudioArray


class DesktopService(OperationService):
    def __init__(
        self, microphone: Microphone, connection: BusClient | None = None
    ) -> None:
        super().__init__(DESKTOP_INTERFACE)
        self.connection: BusClient | None = connection
        self.microphone: Microphone = microphone
        self.lock: asyncio.Lock = asyncio.Lock()
        self.mode: RuntimeMode = RuntimeMode.SLEEP

    async def wake_core(self) -> None:
        connection: BusClient | None = self.connection
        if connection is None:
            raise DBusError(
                "org.senko.Error.Unavailable", "Core connection is unavailable"
            )
        await connection.call(
            CORE_NAME, CORE_PATH, CORE_INTERFACE, "SetMode", "s", ["active"]
        )

    @method()
    async def CaptureScreen(self, operation: 's', deadline_ms: 'u') -> 'ay':
        from senko_client.vision import capture_screen

        return await self.perform(operation, deadline_ms, capture_screen)

    @method()
    def GetMicrophone(self) -> 'bb':
        return [self.microphone.status, self.microphone.active]

    @method()
    async def SetMicrophone(
        self, operation: 's', deadline_ms: 'u', action: 's'
    ) -> 'bb':
        async def change() -> list[bool]:
            try:
                requested: MicrophoneActions = MicrophoneActions[
                    action.upper()
                ]
            except KeyError:
                raise DBusError(
                    "org.senko.Error.InvalidArgument", "Use on, off, or switch"
                ) from None

            async with self.lock:
                enabling: bool = requested == MicrophoneActions.ON or (
                    requested == MicrophoneActions.SWITCH
                    and not self.microphone.status
                )
                if enabling:
                    await self.wake_core()
                    self.mode = RuntimeMode.ACTIVE
                await self.microphone.set_status(requested)
                return [self.microphone.status, self.microphone.active]

        return await self.perform(operation, deadline_ms, change)

    @method()
    async def TogglePushToTalk(
        self, operation: 's', deadline_ms: 'u'
    ) -> 'bbb':
        async def change() -> list[bool]:
            async with self.lock:
                if not self.microphone.push_to_talk:
                    await self.wake_core()
                    self.mode = RuntimeMode.ACTIVE
                await self.microphone.toggle_push_to_talk()
                return [
                    self.microphone.status,
                    self.microphone.active,
                    self.microphone.push_to_talk,
                ]

        return await self.perform(operation, deadline_ms, change)

    @method()
    async def FinishPushToTalk(self) -> 'b':
        async with self.lock:
            return await self.microphone.finish_push_to_talk(restore=False)

    @method()
    async def StreamPCM(
        self,
        operation: 's',
        deadline_ms: 'u',
        response: 's',
        stream: 's',
        generation: 'u',
        sequence: 'u',
        action: 's',
        rate: 'u',
        channels: 'u',
        data: 'ay',
    ) -> '':
        async def receive() -> None:
            if self.mode != RuntimeMode.ACTIVE and action != "cancel":
                raise DBusError(
                    "org.senko.Error.Sleeping", "Playback inactive"
                )
            if rate != RATE or channels != CHANNELS:
                raise DBusError(
                    "org.senko.Error.InvalidAudio",
                    "Expected PCM16 LE mono 24 kHz",
                )

            try:
                await Player().receive_pcm(
                    Packet(
                        response, stream, generation, sequence, action, data
                    )
                )
            except ValueError as error:
                raise DBusError(
                    "org.senko.Error.InvalidAudio", str(error)
                ) from None

        await self.perform(operation, deadline_ms, receive)

    @method()
    async def WaitPlayback(self, operation: 's', deadline_ms: 'u') -> '':
        async def wait() -> None:
            from senko_client.components import Queues

            await Queues.audio_queue.join()

        await self.perform(operation, deadline_ms, wait)

    @method()
    async def Interrupt(self) -> '':
        await Events.on_interrupt.emit()

    @signal()
    def MicrophoneChanged(self, enabled: bool, active: bool) -> 'bb':
        return [enabled, active]


class DesktopIPC:
    def __init__(self, microphone: Microphone) -> None:
        self.microphone: Microphone = microphone
        self.service: DesktopService | None = None
        self.connection: BusClient = BusClient(self.setup, self.cleanup)
        self.player: Player = Player()
        self.mode: RuntimeMode = RuntimeMode.SLEEP
        self.mode_worker: asyncio.Task[None] | None = None
        self.mode_lock: asyncio.Lock = asyncio.Lock()
        self.mode_wakeup: asyncio.Event = asyncio.Event()
        Events.on_interrupt.subscribe(self.interrupt_speech)
        Events.on_audio_complete.subscribe(self.send_audio)
        Events.on_microphone_changed.subscribe(self.publish_microphone)

    async def interrupt_speech(self) -> None:
        await self.player.interrupt()
        try:
            await self.connection.call(
                CORE_NAME,
                CORE_PATH,
                CORE_INTERFACE,
                "InterruptSpeech",
                timeout=2,
            )
        except DBusError, OSError, EOFError, TimeoutError:
            logging.getLogger(__name__).warning(
                "Could not interrupt Core speech"
            )

    async def setup(self, bus: MessageBus) -> None:
        self.service = DesktopService(self.microphone, self.connection)
        bus.export(DESKTOP_PATH, self.service)
        # Статичний опис інтерфейсу дає Desktop змогу підписатися ще до
        # запуску Core.
        node: str = f'''<node><interface name="{CORE_INTERFACE}"><signal name="WorkStatus"><arg type="s"/><arg type="s"/></signal><signal name="VoicePhase"><arg type="s"/><arg type="s"/></signal><signal name="ModeChanged"><arg type="s"/></signal><signal name="AudioOutput"><arg type="s"/><arg type="ay"/></signal><signal name="ResponseStarted"><arg type="s"/></signal></interface></node>'''
        interface: Any = bus.get_proxy_object(
            CORE_NAME, CORE_PATH, node
        ).get_interface(CORE_INTERFACE)
        interface.on_work_status(self.work_status)
        interface.on_voice_phase(self.voice_phase)
        interface.on_mode_changed(self.mode_notified)
        interface.on_audio_output(self.receive_audio)
        interface.on_response_started(self.player.response_started)
        daemon_node: str = '<node><interface name="org.freedesktop.DBus"><signal name="NameOwnerChanged"><arg type="s"/><arg type="s"/><arg type="s"/></signal></interface></node>'
        daemon: Any = bus.get_proxy_object(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", daemon_node
        ).get_interface("org.freedesktop.DBus")
        daemon.on_name_owner_changed(self.owner_changed)
        await request_name(bus, desktop_name())
        self.mode_wakeup.set()

    async def cleanup(self) -> None:
        if self.service is not None:
            await self.service.close()
            await self.apply_mode(RuntimeMode.SLEEP)
            self.service = None
        self.mode_wakeup.set()

    def owner_changed(self, name: str, previous: str, current: str) -> None:
        if name == CORE_NAME:
            self.mode_wakeup.set()

    def mode_notified(self, mode: str) -> None:
        self.mode_wakeup.set()

    async def apply_mode(self, mode: RuntimeMode) -> None:
        async with self.mode_lock:
            if self.service is not None:
                async with self.service.lock:
                    self.service.mode = mode
                    await self.apply_devices(mode)
            else:
                await self.apply_devices(mode)

    async def apply_devices(self, mode: RuntimeMode) -> None:
        if mode == self.mode:
            return
        self.mode = mode

        if mode == RuntimeMode.ACTIVE:
            self.player.start()
            if not self.microphone.status:
                await self.microphone.set_status(MicrophoneActions.ON)
        else:
            self.microphone.push_to_talk = False
            await self.microphone.stop_streaming()
            await self.player.interrupt()
            await self.player.stop()
        await Events.on_mode_changed.emit(mode)

    async def watch_mode(self) -> None:
        while True:
            self.mode_wakeup.clear()
            try:
                await self.connection.wait_ready()
                result: list[Any] = await self.connection.call(
                    CORE_NAME, CORE_PATH, CORE_INTERFACE, "GetMode"
                )
                await self.apply_mode(RuntimeMode(result[0]))
                result = await self.connection.call(
                    CORE_NAME, CORE_PATH, CORE_INTERFACE, "GetWorkStatus"
                )

                await Events.on_work_status.emit(result[0], result[1])
            except ConnectionError, OSError, EOFError, DBusError, TimeoutError:
                await self.apply_mode(RuntimeMode.SLEEP)

            await self.mode_wakeup.wait()

    def work_status(self, activity: str, goal: str) -> None:
        asyncio.create_task(Events.on_work_status.emit(activity, goal))

    def voice_phase(self, response_id: str, phase: str) -> None:
        if response_id not in self.player.interrupted_ids:
            asyncio.create_task(Events.on_voice_phase.emit(response_id, phase))

    def receive_audio(self, response_id: str, data: bytes) -> None:
        if self.mode == RuntimeMode.ACTIVE and len(data) <= MAX_PAYLOAD_SIZE:
            self.player.receive_audio(response_id, data)

    async def publish_microphone(self, enabled: bool) -> None:
        if self.connection.ready.is_set() and self.service is not None:
            self.service.MicrophoneChanged(
                self.microphone.status, self.microphone.active
            )

    async def send_audio(self, audio: AudioArray) -> None:
        if self.mode != RuntimeMode.ACTIVE:
            return
        if audio.nbytes > MAX_AUDIO_SIZE:
            logging.getLogger(__name__).warning(
                "Audio exceeds the 10 MiB input limit"
            )
            return
        await Events.on_voice_phase.emit("", "processing")

        try:
            await self.connection.call(
                CORE_NAME,
                CORE_PATH,
                CORE_INTERFACE,
                "SubmitAudio",
                "ay",
                [audio.astype("<f4", copy=False).tobytes()],
                cancellable=True,
            )
        except (DBusError, OSError, EOFError, TimeoutError) as error:
            await Events.on_voice_phase.emit("", "idle")
            logging.getLogger(__name__).warning(
                "Audio submission failed: %s", error
            )

    async def start(self) -> None:
        self.connection.start()
        self.mode_worker = asyncio.create_task(self.watch_mode())

    async def stop(self) -> None:
        if self.mode_worker is not None:
            self.mode_worker.cancel()
            await asyncio.gather(self.mode_worker, return_exceptions=True)
            self.mode_worker = None
        Events.on_interrupt.unsubscribe(self.interrupt_speech)
        Events.on_audio_complete.unsubscribe(self.send_audio)
        Events.on_microphone_changed.unsubscribe(self.publish_microphone)
        await self.connection.stop()
