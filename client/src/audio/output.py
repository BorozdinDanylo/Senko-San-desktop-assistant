from senko_protocol.meta import SingletonMeta
from senko_protocol.typing import AudioArray
from senko_client.components import Queues
import soundfile as sf
import sounddevice as sd
import asyncio
import io


_lock: asyncio.Lock = asyncio.Lock()


class Player(metaclass=SingletonMeta):
    def __init__(self) -> None:
        self.response_ids: set[str] = set()
        self.interrupted_ids: set[str] = set()
        self.playing: asyncio.Task[None] | None = None

    def response_started(self, response_id: str) -> None:
        self.response_ids.add(response_id)

    def receive_audio(self, response_id: str, data: bytes) -> None:
        self.response_started(response_id)
        if response_id not in self.interrupted_ids:
            Queues.audio_queue.put_nowait((response_id, data))

    async def play_audio(self) -> None:
        while True:
            response_id: str
            audio_data: bytes
            response_id, audio_data = await Queues.audio_queue.get()
            if response_id in self.interrupted_ids:
                Queues.audio_queue.task_done()
                continue

            audio: AudioArray
            samplerate: int
            audio, samplerate = sf.read(
                io.BytesIO(audio_data),
                dtype="float32",
            )

            async with _lock:
                try:
                    if response_id not in self.interrupted_ids:
                        sd.play(audio, samplerate)
                        await asyncio.to_thread(sd.wait)
                finally:
                    Queues.audio_queue.task_done()

    async def interrupt(self) -> None:
        self.interrupted_ids.update(self.response_ids)
        try:
            while True:
                Queues.audio_queue.get_nowait()
                Queues.audio_queue.task_done()
        except asyncio.QueueEmpty:
            pass
        finally:
            sd.stop()

    def start(self) -> None:
        if self.playing is None:
            self.playing = asyncio.create_task(self.play_audio())

    async def stop(self) -> None:
        sd.stop()

        if self.playing is None:
            return

        self.playing.cancel()

        try:
            await self.playing
        except asyncio.CancelledError:
            pass
        finally:
            self.playing = None
