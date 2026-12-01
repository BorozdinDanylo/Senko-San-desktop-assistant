"""Core's WAMP procedures and bridge to its independent local events."""

import numpy as np
from autobahn.asyncio.wamp import ApplicationSession
from autobahn.wamp.exception import ApplicationError
from autobahn.wamp.types import PublishOptions

from core.components.events import Events
from senko_protocol.const import MAX_AUDIO_SIZE
from senko_protocol.enum import MicrophoneActions
from senko_protocol.typing import AudioArray
from senko_protocol.wamp import AUDIO_INPUT, AUDIO_OUTPUT, CORE_STATUS, MICROPHONE_SET, WampClient


class CoreIPC:
    def __init__(self) -> None:
        self.wamp: WampClient = WampClient("core", self.setup)
        Events.on_give_audio.subscribe(self.send_audio_answer)

    async def setup(self, session: ApplicationSession) -> None:
        await session.register(self.receive_audio, AUDIO_INPUT)
        await session.register(self.status, CORE_STATUS)

    @staticmethod
    async def status() -> dict[str, str]:
        return {"status": "ready"}

    @staticmethod
    async def receive_audio(data: bytes) -> dict[str, str]:
        if not isinstance(data, bytes) or len(data) > MAX_AUDIO_SIZE or len(data) % 4:
            raise ApplicationError("senko.error.invalid_audio", "Expected at most 10 MiB of float32 audio")
        audio: AudioArray = np.frombuffer(data, dtype="<f4")
        await Events.on_audio_receiving.emit(audio)
        return {"message": "Audio has been processed"}

    def start(self) -> None:
        self.wamp.start()

    async def close(self) -> None:
        Events.on_give_audio.unsubscribe(self.send_audio_answer)
        await self.wamp.stop()

    async def set_microphone(self, action: MicrophoneActions) -> dict[str, bool]:
        return await self.wamp.call(MICROPHONE_SET, action.name.lower())

    async def send_audio_answer(self, answer: bytes) -> None:
        session: ApplicationSession | None = self.wamp.session
        if session is not None:
            await session.publish(AUDIO_OUTPUT, answer, options=PublishOptions(acknowledge=True))
