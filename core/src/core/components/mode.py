"""Core-owned runtime mode; IPC remains available while workers sleep."""
import asyncio
from collections.abc import Awaitable, Callable
from senko_protocol.enum import RuntimeMode


class ModeState:
    mode: RuntimeMode = RuntimeMode.SLEEP
    changed: asyncio.Event = asyncio.Event()
    silent: bool = False
    requested: RuntimeMode | None = None
    publish: Callable[[RuntimeMode], None] | None = None
    background_pending: int = 0
    input_generation: int = 0
    request_handler: Callable[[RuntimeMode], Awaitable[None]] | None = None

    @classmethod
    async def request(cls, mode: RuntimeMode) -> None:
        if cls.request_handler is None:
            cls.set(mode)
        else:
            await cls.request_handler(mode)

    @classmethod
    def wake_for_background(cls) -> None:
        cls.background_pending += 1
        cls.wake_for_event()

    @classmethod
    def wake_for_event(cls, mode: RuntimeMode = RuntimeMode.SILENT) -> None:
        """Wake from standby; preserve the mode of an already running assistant."""
        if cls.mode == RuntimeMode.SLEEP:
            cls.set(mode)

    @classmethod
    def set(cls, mode: RuntimeMode) -> None:
        if cls.mode != mode:
            cls.mode = mode
            cls.changed.set()
            if cls.publish is not None:
                cls.publish(mode)
