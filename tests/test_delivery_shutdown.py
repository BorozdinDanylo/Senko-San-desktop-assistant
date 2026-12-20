# Перевіряємо, чи встигає завершитися підтвердження доставки під час
# зупинки.

"""Receipt stores outlive shielded dialogue acceptance during Core shutdown."""

import asyncio
from contextlib import AsyncExitStack, closing
from functools import partial
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from core.components.incoming import IncomingMessage
from core.scheduler import Scheduler, scheduler_worker
from core.telegram.config import TelegramConfig
from core.telegram.service import TelegramService
from pipeline import main as pipeline
from senko.models.speaker import Speaker


class DeliveryShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def check_receipt_acceptance(self, source: str) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            config: TelegramConfig = TelegramConfig(
                bot_token="99:test", owner_id=42, directory=root / "telegram"
            )
            telegram: TelegramService = TelegramService(config)
            self.addAsyncCleanup(telegram.bot.close)
            telegram.bot.close = AsyncMock()
            scheduler: Scheduler = Scheduler(root / "schedule.db")

            if source == "telegram":
                telegram.inbox.add("bot", "test", {"text": "request"})
                identifier: int = telegram.inbox.pending()[0][0]
                message: IncomingMessage = IncomingMessage(
                    "request",
                    acknowledge=partial(
                        telegram.inbox.acknowledge, identifier
                    ),
                )
                database: Path = config.directory / "inbox.sqlite3"
                table: str = "inbox"
            else:
                scheduler.create("request", 1)
                scheduler.prepare_due(2)
                identifier = scheduler.db.execute(
                    "SELECT id FROM schedule_events"
                ).fetchone()[0]
                message = IncomingMessage(
                    "request",
                    acknowledge=partial(scheduler.acknowledge, identifier),
                )
                database = root / "schedule.db"
                table = "schedule_events"

            entered: asyncio.Event = asyncio.Event()
            release: asyncio.Event = asyncio.Event()
            telegram_stopped: asyncio.Event = asyncio.Event()
            scheduler_stopped: asyncio.Event = asyncio.Event()

            async def block_producer(stopped: asyncio.Event) -> None:
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

            async def update_content(role: str, text: str) -> None:
                entered.set()
                await release.wait()

            speaker: Any = Speaker.__new__(Speaker)
            speaker.memory = SimpleNamespace(retrieve=AsyncMock())
            speaker.update_content = update_content

            async def supervise(runtime: Any) -> None:
                await speaker.accept_input(message)
                await asyncio.Event().wait()

            async def close_runtime() -> None:
                self.assertTrue(message.stored)

            runtime: Any = SimpleNamespace(
                ipc=SimpleNamespace(
                    connection=SimpleNamespace(wait_closed=AsyncMock())
                ),
                close=AsyncMock(side_effect=close_runtime),
            )
            # Завершення очікування з’єднання безпечне, бо TaskGroup
            # чекає на інші завдання.
            telegram.deliver = partial(block_producer, telegram_stopped)
            telegram.bot.run = AsyncMock(side_effect=asyncio.Event().wait)
            scheduler.run = partial(block_producer, scheduler_stopped)

            async with AsyncExitStack() as patches:
                for patcher in (
                    patch.object(pipeline, "Runtime", return_value=runtime),
                    patch.object(
                        pipeline, "supervise_modes", side_effect=supervise
                    ),
                    patch.object(
                        pipeline.CodexTool, "shutdown", new_callable=AsyncMock
                    ),
                    patch(
                        "core.telegram.service.TelegramConfig.from_env",
                        return_value=config,
                    ),
                    patch(
                        "core.telegram.service.TelegramService",
                        return_value=telegram,
                    ),
                    patch("core.scheduler.Scheduler", return_value=scheduler),
                ):
                    patches.enter_context(patcher)

                worker: asyncio.Task[None] = asyncio.create_task(
                    pipeline.worker()
                )
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    worker.cancel()
                    await asyncio.wait_for(telegram_stopped.wait(), 2)
                    await asyncio.wait_for(scheduler_stopped.wait(), 2)
                    # Джерела подій уже зупинені, але захищений запис
                    # історії ще використовує обидві бази підтверджень.
                    self.assertEqual(
                        telegram.inbox.db.execute("SELECT 1").fetchone()[0], 1
                    )
                    self.assertEqual(
                        scheduler.db.execute("SELECT 1").fetchone()[0], 1
                    )
                finally:
                    release.set()
                    result: list[Any] = await asyncio.gather(
                        worker, return_exceptions=True
                    )
                    self.assertIsInstance(result[0], asyncio.CancelledError)

            self.assertTrue(message.stored)

            with closing(sqlite3.connect(database)) as receipt:
                self.assertEqual(
                    receipt.execute(
                        f"SELECT accepted FROM {table} WHERE id=?",
                        (identifier,),
                    ).fetchone()[0],
                    1,
                )
            for connection in (telegram.inbox.db, scheduler.db):
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")

    async def test_telegram_acceptance_finishes_before_receipt_store_closes(
        self,
    ) -> None:
        await self.check_receipt_acceptance("telegram")

    async def test_scheduled_acceptance_finishes_before_receipt_store_closes(
        self,
    ) -> None:
        await self.check_receipt_acceptance("scheduler")

    async def test_standalone_scheduler_failure_closes_its_database(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / "schedule.db"
            scheduler: Scheduler = Scheduler(path)
            scheduler.create("pending", 1)
            scheduler.prepare_due(2)

            with (
                patch.object(
                    scheduler,
                    "run",
                    new_callable=AsyncMock,
                    side_effect=RuntimeError("failure"),
                ),
                patch("core.scheduler.Scheduler", return_value=scheduler),
            ):
                with self.assertRaisesRegex(RuntimeError, "failure"):
                    await scheduler_worker()

            with self.assertRaises(sqlite3.ProgrammingError):
                scheduler.db.execute("SELECT 1")
            with closing(sqlite3.connect(path)) as receipt:
                self.assertEqual(
                    receipt.execute(
                        "SELECT accepted FROM schedule_events"
                    ).fetchone()[0],
                    0,
                )

    async def test_standalone_telegram_failure_closes_its_database(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service: TelegramService = TelegramService(
                TelegramConfig(directory=Path(directory))
            )
            service.inbox.add("bot", "pending", {"text": "pending"})
            with patch.object(
                service,
                "deliver",
                new_callable=AsyncMock,
                side_effect=RuntimeError("failure"),
            ):
                with self.assertRaises(ExceptionGroup):
                    await service.run()

            with self.assertRaises(sqlite3.ProgrammingError):
                service.inbox.db.execute("SELECT 1")
            with closing(
                sqlite3.connect(Path(directory) / "inbox.sqlite3")
            ) as receipt:
                self.assertEqual(
                    receipt.execute("SELECT accepted FROM inbox").fetchone()[
                        0
                    ],
                    0,
                )

    async def test_telegram_client_close_failure_still_closes_receipts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service: TelegramService = TelegramService(
                TelegramConfig(directory=Path(directory))
            )
            self.addAsyncCleanup(service.bot.close)
            with patch.object(
                service.bot,
                "close",
                new_callable=AsyncMock,
                side_effect=RuntimeError("close failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "close failure"):
                    await service.close()

            with self.assertRaises(sqlite3.ProgrammingError):
                service.inbox.db.execute("SELECT 1")
