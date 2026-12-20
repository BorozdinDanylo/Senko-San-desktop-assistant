# Обробник передає аудіо на розпізнавання й додає отриманий текст до
# черги.

"""Microphone queue adapter for the shared native speech subprocess."""

import asyncio
from contextlib import nullcontext
import logging
from core import meter
from time import monotonic

from core.components import Queues, Events
from core.components.mode import ModeState
from core.routing import Qwen
from core.speech import SpeechService
from senko_protocol.typing import AudioArray


class SpeechToText:
    qwen: Qwen | None = None

    async def transcribe(self, audio: AudioArray) -> str:
        return await SpeechService.shared().transcribe(
            audio.astype("<f4", copy=False).tobytes(), encoded=False
        )

    async def worker(self) -> None:
        while True:
            audio: AudioArray = await Queues.audio_queue.get()
            trace: meter.Trace = getattr(audio, "trace", None) or meter.Trace(
                "voice"
            )
            meter.activate(trace)
            meter.mark("audio_queue")
            started: float = monotonic()
            ModeState.input_generation += 1

            try:
                with self.qwen.foreground() if self.qwen else nullcontext():
                    await Events.on_voice_phase.emit("", "transcribing")
                    text: str = await self.transcribe(audio)
                    meter.mark("stt", started)
                    trace.queued = monotonic()

                    await Events.on_voice_phase.emit("", "transcribed")
                    if text:
                        await Queues.text_analiz.put(meter.Input(text, trace))
                    else:
                        await Events.on_voice_phase.emit("", "idle")
            except (
                OSError,
                ValueError,
                TimeoutError,
                asyncio.IncompleteReadError,
            ):
                logging.getLogger(__name__).warning(
                    "Microphone speech recognition unavailable; check local model configuration"
                )
                await Events.on_voice_phase.emit("", "idle")
            finally:
                Queues.audio_queue.task_done()
