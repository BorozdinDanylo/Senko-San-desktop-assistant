"""Core's native D-Bus methods/signals and independent local events."""

import os

from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError
from dbus_fast.service import method, signal
import numpy as np

from core.components.events import Events
from core.components.queues import Queues
from senko_protocol.const import MAX_AUDIO_SIZE
from senko_protocol.dbus import (
    BusClient, OperationService, CORE_NAME, CORE_PATH, CORE_INTERFACE,
    DESKTOP_PATH, DESKTOP_INTERFACE, MAX_PAYLOAD_SIZE, desktop_name, request_name,
)
from senko_protocol.enum import MicrophoneActions
from senko_protocol.typing import AudioArray


class CoreService(OperationService):
    def __init__(self) -> None:
        super().__init__(CORE_INTERFACE)

    @method()
    def Status(self) -> 's':
        return "ready"

    @method()
    async def SubmitText(self, operation: 's', deadline_ms: 'u', text: 's') -> 's':
        async def receive() -> str:
            if not text.strip():
                raise DBusError("org.senko.Error.InvalidArgument", "Text must not be empty")
            if len(text.encode("utf-8")) > MAX_PAYLOAD_SIZE:
                raise DBusError("org.senko.Error.TooLarge", "Text exceeds the 16 MiB application limit")
            await Queues.text_analiz.put(text)
            return "Text accepted for processing"
        return await self.perform(operation, deadline_ms, receive)

    @method()
    async def SubmitAudio(self, operation: 's', deadline_ms: 'u', data: 'ay') -> 's':
        async def receive() -> str:
            if len(data) > MAX_AUDIO_SIZE or len(data) % 4:
                raise DBusError("org.senko.Error.InvalidAudio", "Expected at most 10 MiB of float32 audio")
            audio: AudioArray = np.frombuffer(data, dtype="<f4")
            await Events.on_audio_receiving.emit(audio)
            return "Audio has been processed"
        return await self.perform(operation, deadline_ms, receive)

    @signal()
    def AudioOutput(self, response_id: str, data: bytes) -> 'say':
        if len(data) > MAX_PAYLOAD_SIZE:
            raise ValueError("Reply audio exceeds the 16 MiB application limit")
        return [response_id, data]

    @signal()
    def ResponseStarted(self, response_id: str) -> 's':
        return response_id


class CoreIPC:
    def __init__(self) -> None:
        self.service: CoreService | None = None
        self.connection: BusClient = BusClient(self.setup, self.cleanup)
        Events.on_response_started.subscribe(self.send_response_started)
        Events.on_give_audio.subscribe(self.send_audio_answer)

    async def setup(self, bus: MessageBus) -> None:
        self.service = CoreService()
        bus.export(CORE_PATH, self.service)
        await request_name(bus, CORE_NAME)

    async def cleanup(self) -> None:
        if self.service is not None:
            await self.service.close()
            self.service = None

    def start(self) -> None:
        self.connection.start()

    async def close(self) -> None:
        Events.on_response_started.unsubscribe(self.send_response_started)
        Events.on_give_audio.unsubscribe(self.send_audio_answer)
        await self.connection.stop()

    async def set_microphone(self, action: MicrophoneActions) -> dict[str, bool]:
        uid: int = int(os.environ.get("SENKO_DESKTOP_UID", str(os.getuid())))
        result: list[bool] = await self.connection.call(
            desktop_name(uid), DESKTOP_PATH, DESKTOP_INTERFACE, "SetMicrophone",
            "s", [action.name.lower()], cancellable=True,
        )
        return dict(zip(("enabled", "active"), result))

    async def send_response_started(self, response_id: str) -> None:
        if self.connection.ready.is_set() and self.service is not None:
            self.service.ResponseStarted(response_id)

    async def send_audio_answer(self, response_id: str, answer: bytes) -> None:
        if self.connection.ready.is_set() and self.service is not None:
            self.service.AudioOutput(response_id, answer)
