# Події Core сповіщають підписників про надходження звуку й перебіг
# відповіді.

from senko_protocol.event import AsyncEvent
from senko_protocol.typing import AudioArray
import numpy as np


class Events:
    on_voice_phase: AsyncEvent[[str, str]] = AsyncEvent()
    on_senko_answer: AsyncEvent[[str]] = AsyncEvent[[str]]()
    on_interrupt: AsyncEvent[[]] = AsyncEvent[[]]()
    on_audio_receiving: AsyncEvent[[AudioArray]] = AsyncEvent[[np.ndarray]]()
    on_response_started: AsyncEvent[[str]] = AsyncEvent()
    on_give_audio: AsyncEvent[[str, bytes]] = AsyncEvent()
