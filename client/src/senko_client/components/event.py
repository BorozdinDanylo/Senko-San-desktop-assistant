from senko_protocol.event import AsyncEvent
from senko_protocol.typing import AudioArray


class Events:
    on_interrupt: AsyncEvent[[]] = AsyncEvent()
    on_microphone_changed: AsyncEvent[[bool]] = AsyncEvent()
    on_audio_complete: AsyncEvent[[AudioArray]] = AsyncEvent()
    on_get_audio: AsyncEvent[[AudioArray]] = AsyncEvent()
