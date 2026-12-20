# Для розпізнавання мовлення й пошуку в пам’яті діє спільний таймер
# бездіяльності.

"""One sleep deadline for both independent native workers."""

import asyncio
import logging
from time import monotonic

from core import meter
from core.components.mode import ModeState
from core.memory.service import MemoryService
from core.speech import SpeechService
from senko_protocol.enum import RuntimeMode


logger: logging.Logger = logging.getLogger(__name__)
SLEEP_SECONDS: float = 120.0


class LocalModels:
    def __init__(self, memory: MemoryService | None) -> None:
        self.workers: list[SpeechService | MemoryService] = [
            SpeechService.shared()
        ]
        if memory is not None and hasattr(memory, "warm"):
            self.workers.append(memory)
        self.loading: dict[
            SpeechService | MemoryService, asyncio.Task[None]
        ] = {}
        self.timer: asyncio.Task[None] | None = None
        self.awake: bool = False
        self.releasing: bool = False
        self.sleep_generation: int = -1

    async def transition(self, mode: RuntimeMode) -> None:
        if mode == RuntimeMode.SLEEP:
            if self.awake or (
                self.timer and self.sleep_generation != ModeState.generation
            ):
                await self.cancel_timer()
                self.sleep_generation = ModeState.generation
                self.awake = False
                self.timer = asyncio.create_task(
                    self.expire(ModeState.generation)
                )
            return

        if not self.awake:
            self.awake = True
            await self.cancel_timer()
            meter.phase = (
                "rewake"
                if any(worker.process for worker in self.workers)
                else "cold"
            )

        for worker in self.workers:
            if worker not in self.loading or self.loading[worker].done():
                self.loading[worker] = asyncio.create_task(
                    self.prepare(worker)
                )

    async def prepare(self, worker: SpeechService | MemoryService) -> None:
        started: float = monotonic()
        try:
            await worker.warm()
            if worker.process:
                logger.info(
                    "%s ready pid=%d seconds=%.3f device=%s",
                    type(worker).__name__,
                    worker.process.pid,
                    monotonic() - started,
                    getattr(worker, "device", "whisper"),
                )
        except (OSError, ValueError, TimeoutError, KeyError) as error:
            logger.warning(
                "%s unavailable (%s)",
                type(worker).__name__,
                type(error).__name__,
            )

    async def expire(self, generation: int) -> None:
        await asyncio.sleep(SLEEP_SECONDS)
        if (
            ModeState.mode == RuntimeMode.SLEEP
            and ModeState.generation == generation
        ):
            await self.release()

    async def cancel_timer(self) -> None:
        timer: asyncio.Task[None] | None = self.timer
        self.timer = None
        if timer:
            if not self.releasing:
                timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)

    async def release(self) -> None:
        self.releasing = True
        try:
            for task in self.loading.values():
                task.cancel()
            await asyncio.gather(
                *self.loading.values(),
                *(worker.close() for worker in self.workers),
                return_exceptions=True,
            )
            self.loading.clear()
        finally:
            self.releasing = False

    async def close(self) -> None:
        await self.cancel_timer()
        await self.release()
