# Вхідне повідомлення має пережити зміну режиму й розбудити обробник
# діалогу.

"""Inputs that survive mode transitions and wake the dialogue worker."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from core.meter import Trace
from core.routing import Route

from core.components.mode import ModeState
from senko_protocol.enum import RuntimeMode


if TYPE_CHECKING:
    from tools.local import Policy


@dataclass
class IncomingMessage:
    text: str
    acknowledge: Callable[[], None] | None = None
    wake_mode: RuntimeMode = RuntimeMode.SILENT
    stored: bool = False
    trace: Trace = field(default_factory=lambda: Trace("background"))
    is_current: Callable[[], bool] | None = None
    owner_text: str | None = None
    media: bool = False
    route: Route | None = None
    policy: Policy | None = None


def submit_incoming(message: IncomingMessage) -> None:
    from core.components.queues import Queues

    Queues.text_analiz.put_nowait(message)
    ModeState.background_pending += 1
    ModeState.wake_for_event(message.wake_mode)
