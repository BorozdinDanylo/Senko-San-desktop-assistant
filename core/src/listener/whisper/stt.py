from core.components import Queues, Events
from core.components.mode import ModeState
from faster_whisper import WhisperModel
from senko_protocol.typing import AudioArray
import asyncio


class SpeechToText:
    def __init__(self) -> None:
        self.model: WhisperModel = WhisperModel(
            "large-v3",
            device="cuda",
            compute_type="float16",
            local_files_only=True,
        )

    def transcribe(self, audio: AudioArray) -> str:
        segments, _ = self.model.transcribe(
            audio,
            language="uk",
            vad_filter=True,
        )

        return " ".join(
            segment.text.strip()
            for segment in segments
        ).strip()

    async def worker(self) -> None:
        while True:
            audio: AudioArray = await Queues.audio_queue.get()
            ModeState.input_generation += 1
            try:
                text: str = await asyncio.to_thread(self.transcribe, audio)
                if text:
                    print(text)
                    await Queues.text_analiz.put(text)
                else:
                    await Events.on_voice_phase.emit("", "idle")
            finally:
                Queues.audio_queue.task_done()
