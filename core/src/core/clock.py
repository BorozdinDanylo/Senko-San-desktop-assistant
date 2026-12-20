# Для розкладу й дат власника використовуємо спільний часовий пояс.

"""Owner-local time for scheduling, correspondence and daily API accounting."""

from datetime import datetime
import os
from zoneinfo import ZoneInfo


def default_timezone() -> str:
    configured: str = (
        os.getenv("SENKO_TIMEZONE", "").strip() or "Europe/Berlin"
    )
    ZoneInfo(configured)
    return configured


def owner_now() -> datetime:
    return datetime.now(ZoneInfo(default_timezone()))
