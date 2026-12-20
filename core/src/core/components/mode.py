# Core зберігає режим незалежно від того, які обробники зараз активні.

"""Core-owned runtime mode; IPC remains available while workers sleep."""

import asyncio
from collections.abc import Awaitable, Callable
from senko_protocol.enum import RuntimeMode


class ModeState:
    account_wake: bool = False
    review_pending: bool = False
    generation: int = 0
    mode: RuntimeMode = RuntimeMode.SLEEP
    changed: asyncio.Event = asyncio.Event()
    silent: bool = False
    activity: str = "idle"
    work_goal: str = ""
    publish_work: Callable[[str, str], None] | None = None
    requested: RuntimeMode | None = None
    pending_voice: str | None = None
    publish: Callable[[RuntimeMode], None] | None = None
    background_pending: int = 0
    input_generation: int = 0
    request_handler: Callable[[RuntimeMode], Awaitable[None]] | None = None

    @classmethod
    def set_work(
        cls, activity: str | None = None, goal: str | None = None
    ) -> None:
        if activity is not None:
            cls.activity = activity
        if goal is not None:
            cls.work_goal = goal
        if cls.publish_work is not None:
            cls.publish_work(cls.activity, cls.work_goal)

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
            if mode != RuntimeMode.ACTIVE:
                cls.pending_voice = None
            if mode != RuntimeMode.SILENT:
                cls.account_wake = False
            cls.generation += 1
            cls.mode = mode
            cls.set_work("idle", "")
            cls.changed.set()
            if cls.publish is not None:
                cls.publish(mode)
