# Перевіряємо час спрацювання, повторення й збереження подій розкладу.

"""Durable assistant events, cancellation, coalescing, and calendar transitions."""

import asyncio
from datetime import datetime
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from core.components.incoming import IncomingMessage
from core.components.mode import ModeState
from core.components.queues import Queues
from core.scheduler import Scheduler, local_datetime, next_calendar
from senko.models.speaker import Speaker
from senko_protocol.enum import RuntimeMode
from tools import Tool
from tools.time import TimeTool


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.enterContext(
            patch.dict(
                "os.environ", SENKO_USAGE_DB=self.directory.name + "/usage.db"
            )
        )
        self.path: Path = Path(self.directory.name) / "scheduler.db"
        self.scheduler: Scheduler = Scheduler(self.path)

    def tearDown(self) -> None:
        self.scheduler.close()
        self.directory.cleanup()

    def pending_count(self) -> int:
        return self.scheduler.db.execute(
            "SELECT COUNT(*) FROM schedule_events WHERE accepted=0"
        ).fetchone()[0]

    async def test_default_owner_zone_is_berlin_even_on_utc_host(self) -> None:
        with patch.dict("os.environ", {"SENKO_TIMEZONE": "", "TZ": "UTC"}):
            self.assertEqual(
                json.loads(await TimeTool.now(None))["timezone"],
                "Europe/Berlin",
            )
            self.assertEqual(
                json.loads(await TimeTool.now("Europe/Kyiv"))["timezone"],
                "Europe/Kyiv",
            )
            self.scheduler.create(
                "summer",
                datetime(2026, 7, 1, 10, tzinfo=ZoneInfo("UTC")).timestamp(),
            )
            self.scheduler.create(
                "winter",
                datetime(2026, 1, 1, 10, tzinfo=ZoneInfo("UTC")).timestamp(),
            )
            times: dict[str, str] = {
                row["text"]: row["wall_time"] for row in self.scheduler.list()
            }
            self.assertEqual(
                times, {"summer": "12:00:00", "winter": "11:00:00"}
            )

        with patch.dict("os.environ", {"SENKO_TIMEZONE": "Europe/Paris"}):
            self.assertEqual(
                json.loads(await TimeTool.now(None))["timezone"],
                "Europe/Paris",
            )

    async def test_restart_keeps_events_until_history_acceptance(self) -> None:
        identifier: str = self.scheduler.create("check authorized task", 100)
        self.scheduler.prepare_due(110)
        self.scheduler.close()
        self.scheduler = Scheduler(self.path)
        self.assertEqual(self.pending_count(), 1)

        with patch("core.scheduler.submit_incoming") as submit:
            self.scheduler.deliver()
            self.scheduler.deliver()

        submit.assert_called_once()
        message: IncomingMessage = submit.call_args.args[0]
        self.assertIn(identifier, message.text)
        self.assertIn("not a new owner instruction", message.text)
        self.assertEqual(message.wake_mode, RuntimeMode.SILENT)
        self.assertTrue(
            message.is_current is not None and message.is_current()
        )
        assert message.acknowledge is not None
        message.acknowledge()
        self.scheduler.close()
        self.scheduler = Scheduler(self.path)
        self.assertEqual(self.pending_count(), 0)
        self.scheduler.prepare_due(200)
        self.assertEqual(self.pending_count(), 0)

    async def test_repeats_coalesce_missed_and_unaccepted_events(self) -> None:
        self.scheduler.create("periodic check", 100, interval=10)
        self.scheduler.prepare_due(145)
        self.assertEqual(self.pending_count(), 1)
        self.assertEqual(self.scheduler.list()[0]["due"], 150)
        self.scheduler.prepare_due(175)
        self.assertEqual(self.pending_count(), 1)
        self.assertEqual(self.scheduler.list()[0]["due"], 180)
        self.scheduler.acknowledge(1)
        self.scheduler.prepare_due(180)
        self.assertEqual(self.pending_count(), 1)
        self.assertEqual(self.scheduler.list()[0]["due"], 190)

    async def test_cancel_and_update_invalidate_queued_events(self) -> None:
        identifier: str = self.scheduler.create("old", 100)
        self.scheduler.prepare_due(100)
        with patch("core.scheduler.submit_incoming") as submit:
            self.scheduler.deliver()

        message: IncomingMessage = submit.call_args.args[0]
        self.scheduler.update(identifier, "new", 200, None, None, "UTC")
        self.assertFalse(
            message.is_current is not None and message.is_current()
        )
        self.assertEqual(self.scheduler.queued, set())
        self.assertEqual(self.pending_count(), 0)
        self.assertEqual(self.scheduler.list()[0]["revision"], 2)
        self.scheduler.prepare_due(200)
        self.assertEqual(self.pending_count(), 1)
        self.scheduler.cancel(identifier)
        self.assertEqual(self.pending_count(), 0)
        self.scheduler.prepare_due(300)
        self.assertEqual(self.pending_count(), 0)
        self.assertEqual(self.scheduler.list()[0]["active"], 0)

    async def test_bad_update_leaves_original_schedule(self) -> None:
        identifier: str = self.scheduler.create("original", 100)
        interval: float | None
        cadence: str | None

        for interval, cadence in ((0, None), (10, "daily"), (None, "monthly")):
            with self.assertRaises(ValueError):
                self.scheduler.update(
                    identifier, "bad", 200, interval, cadence, "UTC"
                )

        self.assertEqual(self.scheduler.list()[0]["text"], "original")
        with self.assertRaises(ValueError):
            self.scheduler.cancel("unknown")

    async def test_daily_wall_clock_survives_dst_gap_and_fold(self) -> None:
        zone: ZoneInfo = ZoneInfo("Europe/Berlin")
        spring: float = datetime(2026, 3, 28, 2, 30, tzinfo=zone).timestamp()
        shifted: float = next_calendar(
            spring, spring, "daily", zone.key, "02:30:00"
        )
        self.assertEqual(
            datetime.fromtimestamp(shifted, zone).isoformat(),
            "2026-03-29T03:00:00+02:00",
        )
        restored: float = next_calendar(
            shifted, shifted, "daily", zone.key, "02:30:00"
        )
        self.assertEqual(
            datetime.fromtimestamp(restored, zone).isoformat(),
            "2026-03-30T02:30:00+02:00",
        )
        fold: datetime = local_datetime(datetime(2026, 10, 25, 2, 30), zone)
        self.assertEqual(fold.fold, 0)
        self.assertEqual(fold.isoformat(), "2026-10-25T02:30:00+02:00")

        with patch.object(Scheduler, "current", self.scheduler):
            await TimeTool.create_alarm(
                "gap", "2026-03-29T02:30:00", zone.key, "daily"
            )
        self.assertEqual(self.scheduler.list()[0]["wall_time"], "02:30:00")

    async def test_weekly_missed_events_keep_weekday_and_local_hour(
        self,
    ) -> None:
        zone: ZoneInfo = ZoneInfo("Europe/Berlin")
        start: float = datetime(2026, 3, 22, 9, tzinfo=zone).timestamp()
        now: float = datetime(2026, 4, 8, 12, tzinfo=zone).timestamp()
        result: float = next_calendar(
            start, now, "weekly", zone.key, "09:00:00"
        )
        self.assertEqual(
            datetime.fromtimestamp(result, zone).isoformat(),
            "2026-04-12T09:00:00+02:00",
        )

    async def test_delivery_wakes_sleep_preserves_active_without_notifying(
        self,
    ) -> None:
        mode: RuntimeMode
        for mode in (RuntimeMode.SLEEP, RuntimeMode.ACTIVE):
            identifier: str = self.scheduler.create("internal only", 100)
            self.scheduler.prepare_due(100)
            queue: asyncio.Queue[str | IncomingMessage] = asyncio.Queue()

            with (
                patch.object(Queues, "text_analiz", queue),
                patch.multiple(
                    ModeState,
                    mode=mode,
                    changed=asyncio.Event(),
                    background_pending=0,
                    publish=None,
                ),
            ):
                self.scheduler.deliver()
                self.assertEqual(
                    ModeState.mode,
                    RuntimeMode.SILENT
                    if mode == RuntimeMode.SLEEP
                    else RuntimeMode.ACTIVE,
                )
                self.assertEqual(queue.qsize(), 1)
                self.assertEqual(ModeState.background_pending, 1)

            self.scheduler.cancel(identifier)

    async def test_worker_idles_until_edit_and_delivers_due(self) -> None:
        delivered: asyncio.Event = asyncio.Event()
        with patch(
            "core.scheduler.submit_incoming",
            side_effect=lambda message: delivered.set(),
        ):
            task: asyncio.Task[None] = asyncio.create_task(
                self.scheduler.run()
            )
            try:
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.scheduler.create("wake", 1)
                await asyncio.wait_for(delivered.wait(), 1)
                self.assertFalse(task.done())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_cancelled_queued_event_skips_model(self) -> None:
        queue: asyncio.Queue[str | IncomingMessage] = asyncio.Queue()
        queue.put_nowait(
            IncomingMessage(text="cancelled", is_current=lambda: False)
        )
        speaker: Speaker = Speaker.__new__(Speaker)

        with (
            patch.object(Queues, "text_analiz", queue),
            patch.object(
                speaker, "respond", new_callable=AsyncMock
            ) as respond,
            patch.object(
                speaker, "accept_input", new_callable=AsyncMock
            ) as accept,
            patch.object(ModeState, "background_pending", 1),
        ):
            task: asyncio.Task[None] = asyncio.create_task(speaker.live())
            try:
                await asyncio.wait_for(queue.join(), 1)
                self.assertEqual(ModeState.background_pending, 0)
                accept.assert_not_called()
                respond.assert_not_called()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_time_tools_and_registration(self) -> None:
        with (
            patch.object(Scheduler, "current", self.scheduler),
            patch.dict("os.environ", {"SENKO_TIMEZONE": "Europe/Berlin"}),
        ):
            now: dict[str, Any] = json.loads(await TimeTool.now(None))
            self.assertEqual(now["timezone"], "Europe/Berlin")
            result: dict[str, str] = json.loads(
                await TimeTool.create_alarm(
                    "check", "2026-12-20T09:00:00", None, "daily"
                )
            )

            await TimeTool.update(
                result["schedule_id"],
                "changed",
                "2026-12-21T09:00:00",
                "UTC",
                60,
                None,
            )
            self.assertEqual(
                json.loads(await TimeTool.list())[0]["text"], "changed"
            )
            await TimeTool.cancel(result["schedule_id"])

            with self.assertRaises(ValueError):
                await TimeTool.create_timer("bad", -1, None)

        self.assertTrue(
            {
                "time_now",
                "time_create_timer",
                "time_create_alarm",
                "time_list",
                "time_update",
                "time_cancel",
            }
            <= Tool.tools.keys()
        )

    async def test_retention_preserves_pending_but_prunes_old_accepted(
        self,
    ) -> None:
        self.scheduler.create("pending", 100)
        accepted: str = self.scheduler.create("accepted", 101)
        self.scheduler.prepare_due(110)
        event: Any = self.scheduler.db.execute(
            "SELECT id FROM schedule_events WHERE schedule_id=?", (accepted,)
        ).fetchone()
        self.scheduler.acknowledge(event["id"])
        self.scheduler.prepare_due(40 * 86400)
        self.assertEqual(self.pending_count(), 1)
        self.assertEqual(
            [row["text"] for row in self.scheduler.list()], ["pending"]
        )


if __name__ == "__main__":
    unittest.main()
