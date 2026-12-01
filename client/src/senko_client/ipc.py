"""Desktop procedures and WAMP events, independent of Core's session."""

import asyncio
import logging

from autobahn.asyncio.wamp import ApplicationSession
from autobahn.wamp.exception import ApplicationError, TransportLost
from autobahn.wamp.types import PublishOptions

from audio import Microphone
from senko_client.components import Events, Queues
from senko_protocol.const import MAX_AUDIO_SIZE
from senko_protocol.enum import MicrophoneActions
from senko_protocol.typing import AudioArray
from senko_protocol.wamp import (
    AUDIO_INPUT, AUDIO_OUTPUT, MICROPHONE_CHANGED, MICROPHONE_GET, MICROPHONE_SET,
    WampClient,
)


class DesktopIPC:
    def __init__(self, microphone: Microphone) -> None:
        self.microphone: Microphone = microphone
        self.wamp: WampClient = WampClient("desktop", self.setup)
        self._microphone_lock: asyncio.Lock = asyncio.Lock()
        Events.on_audio_complete.subscribe(self.send_audio)
        Events.on_microphone_changed.subscribe(self.publish_microphone)

    async def setup(self, session: ApplicationSession) -> None:
        await session.subscribe(self.receive_audio, AUDIO_OUTPUT)
        await session.register(self.get_microphone, MICROPHONE_GET)
        await session.register(self.set_microphone, MICROPHONE_SET)

    async def get_microphone(self) -> dict[str, bool]:
        return {"enabled": self.microphone.status, "active": self.microphone.active}

    async def set_microphone(self, action: str) -> dict[str, bool]:
        try:
            requested: MicrophoneActions = MicrophoneActions[action.upper()]
        except (KeyError, AttributeError) as error:
            raise ApplicationError("senko.error.invalid_argument", "Use on, off, or switch") from error

        async with self._microphone_lock:
            await self.microphone.set_status(requested)
            return await self.get_microphone()

    async def publish_microphone(self, enabled: bool) -> None:
        session: ApplicationSession | None = self.wamp.session
        if session is not None:
            try:
                await session.publish(
                    MICROPHONE_CHANGED, await self.get_microphone(),
                    options=PublishOptions(acknowledge=True),
                )
            except TransportLost:
                logging.getLogger(__name__).warning("Microphone changed while router disconnected")

    @staticmethod
    async def receive_audio(data: bytes) -> None:
        await Queues.audio_queue.put(data)

    async def send_audio(self, audio: AudioArray) -> None:
        if audio.nbytes > MAX_AUDIO_SIZE:
            logging.getLogger(__name__).warning("Audio exceeds the 10 MiB input limit")
            return
        try:
            await self.wamp.call(AUDIO_INPUT, audio.astype("<f4", copy=False).tobytes())
        except (ApplicationError, TransportLost, TimeoutError) as error:
            logging.getLogger(__name__).warning("Audio submission failed: %s", error)

    async def start(self) -> None:
        self.wamp.start()

    async def stop(self) -> None:
        Events.on_audio_complete.unsubscribe(self.send_audio)
        Events.on_microphone_changed.unsubscribe(self.publish_microphone)
        await self.wamp.stop()
