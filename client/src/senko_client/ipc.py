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
from senko_protocol.dbus import (
    BusClient, OperationService, CORE_NAME, CORE_PATH, CORE_INTERFACE,
    DESKTOP_PATH, DESKTOP_INTERFACE, MAX_PAYLOAD_SIZE, desktop_name, request_name,
)
from senko_protocol.enum import MicrophoneActions
from senko_protocol.typing import AudioArray


class DesktopService(OperationService):
    def __init__(self, microphone: Microphone) -> None:
        super().__init__(DESKTOP_INTERFACE)
        self.microphone: Microphone = microphone
        self.lock: asyncio.Lock = asyncio.Lock()

    @method()
    def GetMicrophone(self) -> 'bb':
        return [self.microphone.status, self.microphone.active]

    @method()
    async def SetMicrophone(self, operation: 's', deadline_ms: 'u', action: 's') -> 'bb':
        async def change() -> list[bool]:
            try:
                requested: MicrophoneActions = MicrophoneActions[action.upper()]
            except KeyError:
                raise DBusError("org.senko.Error.InvalidArgument", "Use on, off, or switch") from None
            async with self.lock:
                await self.microphone.set_status(requested)
                return [self.microphone.status, self.microphone.active]
        return await self.perform(operation, deadline_ms, change)

    @method()
    async def TogglePushToTalk(self, operation: 's', deadline_ms: 'u') -> 'bbb':
        async def change() -> list[bool]:
            async with self.lock:
                await self.microphone.toggle_push_to_talk()
                return [self.microphone.status, self.microphone.active, self.microphone.push_to_talk]
        return await self.perform(operation, deadline_ms, change)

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
        Events.on_interrupt.subscribe(self.player.interrupt)
        Events.on_audio_complete.subscribe(self.send_audio)
        Events.on_microphone_changed.subscribe(self.publish_microphone)

    async def setup(self, bus: MessageBus) -> None:
        self.service = DesktopService(self.microphone)
        bus.export(DESKTOP_PATH, self.service)
        # Static public introspection lets Desktop subscribe before Core exists.
        node: str = f'''<node><interface name="{CORE_INTERFACE}"><signal name="AudioOutput"><arg type="s"/><arg type="ay"/></signal><signal name="ResponseStarted"><arg type="s"/></signal></interface></node>'''
        interface: Any = bus.get_proxy_object(CORE_NAME, CORE_PATH, node).get_interface(CORE_INTERFACE)
        interface.on_audio_output(self.receive_audio)
        interface.on_response_started(self.player.response_started)
        await request_name(bus, desktop_name())

    async def cleanup(self) -> None:
        if self.service is not None:
            await self.service.close()
            self.service = None

    def receive_audio(self, response_id: str, data: bytes) -> None:
        if len(data) <= MAX_PAYLOAD_SIZE:
            self.player.receive_audio(response_id, data)

    async def publish_microphone(self, enabled: bool) -> None:
        if self.connection.ready.is_set() and self.service is not None:
            self.service.MicrophoneChanged(self.microphone.status, self.microphone.active)

    async def send_audio(self, audio: AudioArray) -> None:
        if audio.nbytes > MAX_AUDIO_SIZE:
            logging.getLogger(__name__).warning("Audio exceeds the 10 MiB input limit")
            return
        try:
            await self.connection.call(
                CORE_NAME, CORE_PATH, CORE_INTERFACE, "SubmitAudio", "ay",
                [audio.astype("<f4", copy=False).tobytes()], cancellable=True,
            )
        except (DBusError, OSError, EOFError, TimeoutError) as error:
            logging.getLogger(__name__).warning("Audio submission failed: %s", error)

    async def start(self) -> None:
        self.connection.start()

    async def stop(self) -> None:
        Events.on_interrupt.unsubscribe(self.player.interrupt)
        Events.on_audio_complete.unsubscribe(self.send_audio)
        Events.on_microphone_changed.unsubscribe(self.publish_microphone)
        await self.connection.stop()
