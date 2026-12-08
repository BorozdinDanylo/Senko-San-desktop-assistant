from voice.model import SENKO_SAN_VOICE_ID, SENKO_SAN_API_KEY
from voice import clear_queue
from core.components import Queues, Events
from ..model import AudioDict
from senko import NewMessage
from fishaudio.client import AsyncFishAudio
import asyncio
import logging
from time import monotonic


logger: logging.Logger = logging.getLogger(__name__)


class SenkoVoice:
    def __init__(self) -> None:
        self.client: AsyncFishAudio = AsyncFishAudio(api_key=SENKO_SAN_API_KEY)
        self.audio_queue: asyncio.Queue[AudioDict] = asyncio.Queue[AudioDict]()

        Events.on_interrupt.subscribe(self.stop_talking)

    async def tts_worker(self) -> None:
        while True:
            response_id: str
            text: str
            response_id, text = await Queues.tts_queue.get()
            try:
                print(f"text on stt {text}")

                generation: int = NewMessage.generation
                started_at: float = monotonic()
                audio: bytes = await self.client.tts.convert(
                    text=text,
                    reference_id=SENKO_SAN_VOICE_ID,
                    model="s2.1-pro-free",  # type: ignore[arg-type]
                    format="wav",
                )

                logger.info("Fish Audio conversion response=%s duration=%.3fs", response_id, monotonic() - started_at)

                if generation != NewMessage.generation:
                    continue

                await self.audio_queue.put(AudioDict(
                    text=text,
                    audio=audio,
                    generation=generation,
                    response_id=response_id,
                ))
            finally:
                Queues.tts_queue.task_done()

    async def speak(self) -> None:
        while True:
            audio: AudioDict = await self.audio_queue.get()

            try:
                await Events.on_give_audio.emit(audio["response_id"], audio["audio"])

                if audio["generation"] == NewMessage.generation:
                    NewMessage.spoken(audio["text"])
            finally:
                self.audio_queue.task_done()

    async def stop_talking(self) -> None:
        NewMessage.interrupt()
        clear_queue(Queues.tts_queue)
        clear_queue(self.audio_queue)




