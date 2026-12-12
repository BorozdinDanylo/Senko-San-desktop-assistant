"""Microphone queue adapter for the shared native speech subprocess."""
import asyncio
import logging

from core.components import Queues, Events
from core.components.mode import ModeState
from core.speech import SpeechService
from senko_protocol.typing import AudioArray


class SpeechToText:
    async def transcribe(self, audio: AudioArray) -> str:
        return await SpeechService.shared().transcribe(audio.astype("<f4", copy=False).tobytes(), encoded=False)

    async def worker(self) -> None:
        while True:
            audio: AudioArray = await Queues.audio_queue.get()
            ModeState.input_generation += 1
            try:
                await Events.on_voice_phase.emit("", "transcribing")
                text: str = await self.transcribe(audio)
                await Events.on_voice_phase.emit("", "transcribed")
                if text:
                    await Queues.text_analiz.put(text)
                else:
                    await Events.on_voice_phase.emit("", "idle")
            except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
                logging.getLogger(__name__).warning("Microphone speech recognition unavailable; check local model configuration")
                await Events.on_voice_phase.emit("", "idle")
            finally:
                Queues.audio_queue.task_done()
