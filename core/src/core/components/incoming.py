"""Inputs that survive mode transitions and wake the dialogue worker."""
from collections.abc import Callable
from dataclasses import dataclass, field
from core.meter import Trace

from core.components.mode import ModeState
from senko_protocol.enum import RuntimeMode


@dataclass
class IncomingMessage:
    text: str
    acknowledge: Callable[[], None] | None = None
    wake_mode: RuntimeMode = RuntimeMode.SILENT
    stored: bool = False
    trace: Trace = field(default_factory=lambda: Trace("background"))
    is_current: Callable[[], bool] | None = None


def submit_incoming(message: IncomingMessage) -> None:
    from core.components.queues import Queues

    Queues.text_analiz.put_nowait(message)
    ModeState.background_pending += 1
    ModeState.wake_for_event(message.wake_mode)
