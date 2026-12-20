# Підписники отримують зміни стану інтерфейсу й аудіоподії.

from senko_protocol.event import AsyncEvent
from senko_protocol.enum import RuntimeMode
from senko_protocol.typing import AudioArray


class Events:
    on_work_status: AsyncEvent[[str, str]] = AsyncEvent()
    on_voice_phase: AsyncEvent[[str, str]] = AsyncEvent()
    on_mode_changed: AsyncEvent[[RuntimeMode]] = AsyncEvent()
    on_interrupt: AsyncEvent[[]] = AsyncEvent()
    on_microphone_changed: AsyncEvent[[bool]] = AsyncEvent()
    on_audio_complete: AsyncEvent[[AudioArray]] = AsyncEvent()
    on_get_audio: AsyncEvent[[AudioArray]] = AsyncEvent()
