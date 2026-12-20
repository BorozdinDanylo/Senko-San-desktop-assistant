# Перетворюємо заданий час або інтервал на подію планувальника.

"""Assistant-internal scheduling tools; events do not directly notify the owner."""

from datetime import datetime, timezone
import json
import math
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field

from core.clock import default_timezone
from core.scheduler import Scheduler, local_datetime
from tools.types.tool import Tool


def _scheduler() -> Scheduler:
    if Scheduler.current is None:
        raise RuntimeError("Scheduler worker is not running")
    return Scheduler.current


def _deadline(value: str, zone: str | None) -> float:
    parsed: datetime = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = local_datetime(parsed, ZoneInfo(zone or default_timezone()))
    return parsed.timestamp()


def _wall_time(value: str, zone: str | None) -> str:
    parsed: datetime = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(ZoneInfo(zone or default_timezone()))
    return parsed.strftime("%H:%M:%S")


class TimeTool(Tool):
    @staticmethod
    @Tool.tool
    async def now(
        zone: Annotated[
            str | None,
            Field(
                description="IANA timezone, or null for owner timezone (Europe/Berlin by default)"
            ),
        ],
    ) -> str:
        """Return current date/time, UTC timestamp and timezone."""
        name: str = zone or default_timezone()
        now: datetime = datetime.now(ZoneInfo(name))
        return json.dumps(
            {
                "datetime": now.isoformat(),
                "timezone": name,
                "utc": now.astimezone(timezone.utc).isoformat(),
            }
        )

    @staticmethod
    @Tool.tool
    async def create_timer(
        text: Annotated[
            str,
            Field(
                description="Internal event context for yourself; preserve task references and existing owner-authorized scope"
            ),
        ],
        seconds: Annotated[
            float, Field(description="Positive delay in seconds")
        ],
        repeat_seconds: Annotated[
            float | None,
            Field(
                description="Repeat interval >=1 second, or null for one event"
            ),
        ],
    ) -> str:
        """Schedule an internal event after a delay. Wakes Sleep into Silent; does not notify the owner or authorize actions."""
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Delay must be finite and positive")
        identifier: str = _scheduler().create(
            text,
            datetime.now(timezone.utc).timestamp() + seconds,
            interval=repeat_seconds,
        )
        return json.dumps({"schedule_id": identifier})

    @staticmethod
    @Tool.tool
    async def create_alarm(
        text: Annotated[
            str,
            Field(
                description="Internal context; no new authorization is granted by this text"
            ),
        ],
        at: Annotated[
            str,
            Field(
                description="ISO datetime; naive dates use the specified/configured timezone"
            ),
        ],
        zone: Annotated[
            str | None,
            Field(
                description="IANA timezone or null for the owner timezone; used for calendar repeats"
            ),
        ],
        repeat: Annotated[
            str | None,
            Field(
                description="null, daily, or weekly; repeats follow local wall time across DST"
            ),
        ],
    ) -> str:
        """Schedule an internal event at a date/time, optionally daily/weekly. Past deadlines are delivered once promptly."""
        identifier: str = _scheduler().create(
            text,
            _deadline(at, zone),
            cadence=repeat,
            zone=zone,
            wall_time=_wall_time(at, zone),
        )
        return json.dumps({"schedule_id": identifier})

    @staticmethod
    @Tool.tool
    async def list(
        offset: Annotated[
            int,
            Field(
                description="Pagination offset, starting at zero; up to 100 schedules per page"
            ),
        ] = 0,
    ) -> str:
        """Inspect schedule IDs, revisions, states and UTC epoch deadlines. Active first; inactive history retained 30 days past deadline."""
        return json.dumps(_scheduler().list(offset), ensure_ascii=False)

    @staticmethod
    @Tool.tool
    async def update(
        schedule_id: Annotated[str, Field(description="Existing schedule ID")],
        text: Annotated[
            str, Field(description="Replacement internal event context")
        ],
        at: Annotated[
            str,
            Field(
                description="New ISO datetime; naive times use configured timezone"
            ),
        ],
        zone: Annotated[
            str | None,
            Field(
                description="IANA timezone or null for configured owner timezone"
            ),
        ],
        repeat_seconds: Annotated[
            float | None,
            Field(description="Repeat interval >=1 second or null"),
        ],
        repeat: Annotated[
            str | None,
            Field(
                description="daily, weekly, or null; cannot combine with interval repeat"
            ),
        ],
    ) -> str:
        """Replace a schedule definition and invalidate its queued old events. Specify all replacement fields."""
        _scheduler().update(
            schedule_id,
            text,
            _deadline(at, zone),
            repeat_seconds,
            repeat,
            zone,
            _wall_time(at, zone),
        )
        return "Schedule updated; old unaccepted events invalidated."

    @staticmethod
    @Tool.tool
    async def cancel(
        schedule_id: Annotated[
            str,
            Field(
                description="Schedule ID to cancel, including a no-reaction timer after the owner responds"
            ),
        ],
    ) -> str:
        """Cancel future and queued unaccepted events. Already accepted historical events must be checked before acting."""
        _scheduler().cancel(schedule_id)
        return "Schedule cancelled."
