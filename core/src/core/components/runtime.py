# Runtime пов’язує події Core зі службами й відповідає за звільнення
# ресурсів.

from .events import Events
from .queues import Queues
from senko_protocol.meta import SingletonMeta
from senko_protocol.typing import AudioArray
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING
from types import ModuleType
import sys
from core.speech import SpeechService

if TYPE_CHECKING:
    from listener.whisper.stt import SpeechToText
    from senko.models.speaker import Speaker
    from voice.model.senko import SenkoVoice
    from core.ipc import CoreIPC


async def close_terminal() -> None:
    """Close an already imported terminal without loading tool/SDK modules in Sleep."""
    module: ModuleType | None = sys.modules.get("tools.terminal.terminal_tool")
    if module is not None:
        await module.TerminalTool.close()


class Runtime(metaclass=SingletonMeta):
    def __init__(self) -> None:
        from senko.models.speaker import Speaker
        from voice.model.senko import SenkoVoice
        from core.ipc import CoreIPC

        self.stt: SpeechToText | None = None
        self.senko: Speaker = Speaker()

        self.ipc: CoreIPC = CoreIPC(self.finish_response)
        self.voice: SenkoVoice = SenkoVoice(self.ipc.send_pcm)
        self.ipc.start()

    async def finish_response(self) -> None:
        await Queues.audio_queue.join()
        await Queues.text_analiz.join()
        await Queues.tts_queue.join()
        await self.voice.audio_queue.join()

    async def close(self) -> None:
        async with AsyncExitStack() as resources:
            resources.push_async_callback(SpeechService.shared().close)
            resources.push_async_callback(close_terminal)
            resources.push_async_callback(self.senko.history.close)
            resources.push_async_callback(self.senko.client.close)
            if getattr(self.senko, "qwen", None):
                resources.push_async_callback(self.senko.qwen.client.close)
            resources.push_async_callback(self.ipc.close)
            resources.push_async_callback(self.voice.close)

    @staticmethod
    @Events.on_audio_receiving
    async def audio_receiving(audio: AudioArray) -> None:
        await Queues.audio_queue.put(audio)
