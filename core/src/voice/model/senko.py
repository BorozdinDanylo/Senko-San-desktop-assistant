# Обробник синтезує фрази з черги та передає звук для відтворення.

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing
import logging
import os
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
from core.components import Queues, Events
from senko import NewMessage
from senko_protocol.pcm import Packet
from voice import clear_queue
from voice.model import AudioDict, fish
from voice.model.studio import VoiceStudio

if TYPE_CHECKING:
    from fishaudio.client import AsyncFishAudio

logger: logging.Logger = logging.getLogger(__name__)
type Deliver = Callable[[Packet], Awaitable[None]]


class SenkoVoice:
    studio: VoiceStudio | None = None
    active: asyncio.Task[None] | None = None

    def __init__(self, deliver: Deliver | None = None) -> None:
        self.deliver: Deliver | None = deliver
        self.client: AsyncFishAudio | None = None
        match os.getenv("SENKO_TTS_PROVIDER", "fish"):
            case "fish":
                self.client = fish.create_client()
            case "voicestudio":
                self.studio = VoiceStudio()
            case _:
                raise ValueError(
                    "SENKO_TTS_PROVIDER must be fish or voicestudio"
                )
        self.audio_queue: asyncio.Queue[AudioDict] = asyncio.Queue()
        Events.on_interrupt.subscribe(self.stop_talking)

    async def tts_worker(self) -> None:
        try:
            if self.studio:
                try:
                    await self.studio.warm()
                except Exception as error:
                    logger.warning(
                        "VoiceStudio startup failed (%s). Check local setup",
                        type(error).__name__,
                    )
                    await self.studio.close()

            while True:
                response_id: str
                text: str
                response_id, text = await Queues.tts_queue.get()

                try:
                    self.active = asyncio.create_task(
                        self.generate(response_id, text, NewMessage.generation)
                    )
                    await self.active
                except asyncio.CancelledError:
                    worker: asyncio.Task[None] | None = asyncio.current_task()
                    if worker and worker.cancelling():
                        raise
                except Exception as error:
                    reason: str = (
                        f"HTTP {error.response.status_code}"
                        if isinstance(error, httpx.HTTPStatusError)
                        else type(error).__name__
                    )
                    logger.warning(
                        "Speech unavailable response=%s (%s)",
                        response_id,
                        reason,
                    )
                    await Events.on_voice_phase.emit(response_id, "idle")
                finally:
                    self.active = None
                    Queues.tts_queue.task_done()
        finally:
            if self.studio:
                await self.studio.close()

    async def generate(
        self, response_id: str, text: str, generation: int
    ) -> None:
        if generation != NewMessage.generation:
            return
        if not self.studio or not self.deliver:
            audio: bytes
            if self.studio:
                audio = await self.studio.wav(text)
            else:
                assert self.client is not None
                audio = await fish.convert(self.client, text)

            if generation == NewMessage.generation:
                self.audio_queue.put_nowait(
                    AudioDict(
                        text=text,
                        audio=audio,
                        generation=generation,
                        response_id=response_id,
                    )
                )
            return

        stream: str = uuid4().hex
        sequence: int = 0

        try:
            async with aclosing(self.studio.stream(text)) as blocks:
                block: bytes
                async for block in blocks:
                    if generation != NewMessage.generation:
                        return
                    if sequence == 0:
                        sequence = 1
                        await self.deliver(
                            Packet(response_id, stream, generation, 0, "start")
                        )
                    if generation != NewMessage.generation:
                        return
                    await self.deliver(
                        Packet(
                            response_id,
                            stream,
                            generation,
                            sequence,
                            "chunk",
                            block,
                        )
                    )
                    sequence += 1

            if generation == NewMessage.generation:
                await self.deliver(
                    Packet(response_id, stream, generation, sequence, "end")
                )
                sequence = 0
                if generation == NewMessage.generation:
                    NewMessage.spoken(text)
        finally:
            if sequence:
                try:
                    await self.deliver(
                        Packet(
                            response_id, stream, generation, sequence, "cancel"
                        )
                    )
                except Exception:
                    logger.warning("Could not cancel desktop stream")

    async def speak(self) -> None:
        while True:
            audio: AudioDict = await self.audio_queue.get()
            try:
                if audio["generation"] != NewMessage.generation:
                    continue
                await Events.on_give_audio.emit(
                    audio["response_id"], audio["audio"]
                )
                if audio["generation"] == NewMessage.generation:
                    NewMessage.spoken(audio["text"])
            finally:
                self.audio_queue.task_done()

    async def stop_talking(self) -> None:
        NewMessage.interrupt()
        clear_queue(Queues.tts_queue)
        clear_queue(self.audio_queue)
        if (
            self.active
            and not self.active.done()
            and not self.active.cancelling()
        ):
            self.active.cancel()

    async def close(self) -> None:
        Events.on_interrupt.unsubscribe(self.stop_talking)
        await self.stop_talking()
        if self.active:
            await asyncio.gather(self.active, return_exceptions=True)
        if self.studio:
            await self.studio.close()
        if self.client:
            await self.client.close()
