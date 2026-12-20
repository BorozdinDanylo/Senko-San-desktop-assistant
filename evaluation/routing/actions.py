# Перевіряємо локальні дії власника на тимчасових даних без зовнішніх
# одержувачів.

"""Verify local owner actions against disposable state. No external recipients or paid requests."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from typing import Any
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from core import meter
from core.clock import owner_now
from core.components import types
from core.components.mode import ModeState
from core.routing import Route
from core.scheduler import Scheduler
from senko.models.speaker import Speaker
from tools import local


async def run(root: Path) -> None:
    with (
        patch.dict(
            os.environ,
            SENKO_LOCAL_TOOLS="write",
            SENKO_MEMORY_ROOT=str(root / "notes"),
            SENKO_USAGE_DB=str(root / "usage.db"),
            SENKO_TEXT_ROOT=str(root / "documents"),
            SENKO_HYBRID="1",
            SENKO_CODEX_ROOT="",
            OPENAI_API_KEY="disabled",
            SENKO_TIMEZONE="Europe/Berlin",
        ),
        patch.multiple(
            types,
            HISTORY_DB_PATH=root / "history.db",
            MAIN_MEMORIES_PATH=root / "absent",
            NOTES_TO_NEXT_START_PATH=root / "absent",
        ),
        patch.object(
            meter, "begin", side_effect=AssertionError("paid request")
        ),
        patch.object(local, "TODO", root / "todo.md"),
        closing(Scheduler(root / "calendar.db")) as scheduler,
        patch.object(Scheduler, "current", scheduler),
        patch.object(ModeState, "silent", True),
    ):
        (root / "documents").mkdir()
        await local.todo("init")
        speaker: Speaker = Speaker()
        assert speaker.qwen
        speaker.memory.retrieve = AsyncMock()
        speaker.memory.refresh = AsyncMock()
        speaker.memory.search = AsyncMock(return_value=[])

        await speaker.history.load()

        async def submit(prompt: str, tool: str = "") -> str:
            trace: meter.Trace = meter.Trace("text")
            meter.activate(trace)
            await speaker.prepare_turn(prompt, trace)
            assert speaker.route == Route.LOCAL, speaker.route
            await speaker.respond()
            items: list[Any] = speaker.history._history[-2]

            if tool:
                calls: list[Any] = [
                    item
                    for item in items
                    if item.get("type") == "function_call"
                ]
                results: list[Any] = [
                    item
                    for item in items
                    if item.get("type") == "function_call_output"
                ]
                assert (
                    len(calls) == len(results) == 1
                    and calls[0]["name"] == tool
                ), items
                assert calls[0]["call_id"] == results[0]["call_id"], items
                assert json.loads(results[0]["output"])["success"], items
            assert items[-1].get("role") == "assistant", items
            print(prompt, items[-1]["content"])
            return items[-1]["content"]

        try:
            result: str = await submit("Скільки буде 19 помножити на 72?")
            assert "1368" in result and "3368" not in result
            started: float = time()

            await submit("Постав таймер на сім хвилин.", "time_create_timer")
            timer: dict[str, Any] = scheduler.list()[0]
            assert (
                started + 420 <= timer["due"] <= time() + 420
                and timer["interval"] is None
            )
            await submit("Додай у список завдань купити каву.", "todo_create")
            tasks: dict[str, Any] = (await local.todo("list", id=None))[
                "tasks"
            ]
            assert (
                len(tasks) == 1
                and "кав"
                in next(iter(tasks.values()))["description"].casefold()
            )
            await submit(
                "Запам’ятай, що я люблю зелений чай.", "memory_create"
            )
            notes: list[Path] = list((root / "notes").glob("*.md"))
            assert len(notes) == 1 and "чай" in notes[0].read_text().casefold()
            before: str = owner_now().strftime("%H:%M")
            answer: str = await submit("Котра зараз година?")
            assert before in answer or owner_now().strftime("%H:%M") in answer
            tomorrow: datetime = owner_now() + timedelta(days=1)

            await submit(
                "Нагадай мені завтра о дев’ятій ранку перевірити пошту.",
                "time_create_alarm",
            )
            rows: list[dict[str, Any]] = scheduler.list()
            assert len(rows) == 2
            alarm: dict[str, Any] = next(
                row for row in rows if row["id"] != timer["id"]
            )
            due: datetime = datetime.fromtimestamp(
                alarm["due"], ZoneInfo("Europe/Berlin")
            )
            assert due.date() == tomorrow.date() and (
                due.hour,
                due.minute,
            ) == (9, 0), alarm
            assert (
                alarm["zone"] == "Europe/Berlin"
                and not alarm["cadence"]
                and "пошт" in alarm["text"].casefold()
            )
            assert (
                scheduler.db.execute(
                    "SELECT COUNT(*) FROM owner_reminders"
                ).fetchone()[0]
                == 2
            )
            print("Verified 6/6 without external actions")
        finally:
            await speaker.qwen.client.close()
            await speaker.client.close()
            await speaker.history.close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))
