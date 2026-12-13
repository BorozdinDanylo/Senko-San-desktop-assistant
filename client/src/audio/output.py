from senko_protocol.meta import SingletonMeta
from senko_protocol.typing import AudioArray
from senko_client.components import Queues, Events
import numpy as np
import soundfile as sf
import sounddevice as sd
import asyncio
import io
import logging
from time import monotonic


_lock: asyncio.Lock = asyncio.Lock()
logger: logging.Logger = logging.getLogger(__name__)


class Player(metaclass=SingletonMeta):
    def __init__(self) -> None:
        self.volume: int = 100
        self.stream: sd.OutputStream | None = None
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
            try:
                if response_id in self.interrupted_ids:
                    continue

                audio: AudioArray
                samplerate: int
                audio, samplerate = sf.read(io.BytesIO(audio_data), dtype="float32")

                async with _lock:
                    if response_id not in self.interrupted_ids:
                        position: int = 0
                        samples: AudioArray = audio.reshape(-1, 1) if audio.ndim == 1 else audio

                        asyncio_loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()

                        def render(outdata: AudioArray, frames: int, timing: object, status: object) -> None:
                            nonlocal position
                            count: int = min(frames, len(samples) - position)
                            outdata.fill(0)
                            outdata[:count] = np.clip(samples[position:position + count] * (self.volume / 100), -1, 1)
                            if not position and count:
                                delay: float = getattr(timing, "outputBufferDacTime", 0) - getattr(timing, "currentTime", 0)
                                asyncio_loop.call_soon_threadsafe(logger.info, "audio_start response=%s monotonic=%.6f",
                                                                 response_id, monotonic() + delay)
                            position += count
                            if count < frames:
                                raise sd.CallbackStop

                        stream: sd.OutputStream = sd.OutputStream(
                            samplerate=samplerate, channels=samples.shape[1], dtype="float32", callback=render,
                        )
                        self.stream = stream
                        try:
                            stream.start()
                            await Events.on_voice_phase.emit(response_id, "playing")
                            # sd.wait() closes the stream. Running it in a thread
                            # races sd.stop() during interruption and can deadlock
                            # PortAudio. All stream operations stay on this loop.
                            while not stream.closed and stream.active:
                                await asyncio.sleep(0.01)
                        finally:
                            if not stream.closed:
                                stream.stop()
                                stream.close()
                            self.stream = None
            except (sd.PortAudioError, sf.LibsndfileError, OSError, ValueError):
                logger.exception("Cannot play audio for response %s", response_id)
            finally:
                Queues.audio_queue.task_done()
                if Queues.audio_queue.empty() and response_id not in self.interrupted_ids:
                    await Events.on_voice_phase.emit(response_id, "idle")

    async def interrupt(self) -> None:
        self.interrupted_ids.update(self.response_ids)
        try:
            while True:
                Queues.audio_queue.get_nowait()
                Queues.audio_queue.task_done()
        except asyncio.QueueEmpty:
            pass
        finally:
            if self.stream is not None:
                self.stream.abort()
            sd.stop()

    def start(self) -> None:
        if self.playing is None:
            self.playing = asyncio.create_task(self.play_audio())

    async def stop(self) -> None:
        if self.stream is not None:
            self.stream.abort()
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
