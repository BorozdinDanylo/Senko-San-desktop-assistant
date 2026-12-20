# Буфер поєднує мережеві пакети PCM з порціями звуку, які запитує
# аудіопристрій.

"""One producer on the event loop, one PortAudio callback consuming the deque."""

import asyncio
from collections import deque
import logging
from time import monotonic

import numpy as np
import sounddevice as sd
from senko_protocol.pcm import Packet
from senko_protocol.typing import AudioArray

logger: logging.Logger = logging.getLogger(__name__)


class Playback:
    def __init__(self, start: Packet) -> None:
        self.start: Packet = start
        self.sequence: int = 1
        self.blocks: deque[AudioArray] = deque()
        self.offset: int = 0
        self.ended: bool = False
        self.cancelled: bool = False
        self.started: bool = False
        self.updated: float = monotonic()
        self.loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()

    def matches(self, packet: Packet) -> bool:
        return (
            packet.response == self.start.response
            and packet.stream == self.start.stream
            and packet.generation == self.start.generation
        )

    async def append(self, packet: Packet) -> None:
        # Обмежуємо чергу п’ятьма блоками, щоб синтез не випереджав
        # програвач надто сильно.
        while len(self.blocks) >= 5 and not self.cancelled:
            await asyncio.sleep(0.005)
        if self.cancelled or self.ended or packet.sequence != self.sequence:
            raise ValueError("Stale or unordered audio")
        self.sequence += 1
        self.updated = monotonic()

        if packet.action == "end":
            self.ended = True
        else:
            samples: AudioArray = np.frombuffer(
                packet.data, dtype="<i2"
            ).astype(np.float32)
            self.blocks.append(samples / 32768)

    def render(
        self, out: AudioArray, frames: int, timing: object, volume: int
    ) -> None:
        # Спершу заповнюємо буфер тишею на випадок, якщо даних вистачить
        # лише на частину кадру.
        out.fill(0)
        position: int = 0
        while position < frames and self.blocks and not self.cancelled:
            block: AudioArray = self.blocks[0]
            count: int = min(len(block) - self.offset, frames - position)
            if not self.started:
                self.started = True
                delay: float = getattr(
                    timing, "outputBufferDacTime", 0
                ) - getattr(timing, "currentTime", 0)
                self.loop.call_soon_threadsafe(
                    logger.info,
                    "audio_start response=%s monotonic=%.6f",
                    self.start.response,
                    monotonic() + delay,
                )

            # Коли кадр закінчується посеред блоку, наступне читання
            # почнеться зі збереженого зміщення.
            out[position : position + count, 0] = np.clip(
                block[self.offset : self.offset + count] * (volume / 100),
                -1,
                1,
            )
            position += count
            self.offset += count
            if self.offset == len(block):
                self.blocks.popleft()
                self.offset = 0

        if self.cancelled:
            raise sd.CallbackAbort
        if self.ended and not self.blocks:
            raise sd.CallbackStop
