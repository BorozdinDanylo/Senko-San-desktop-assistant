# Перевіряємо облік витрат і застосування лімітів.

import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import meter


class MeterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        directory: str = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch.dict(
                os.environ,
                SENKO_USAGE_DB=directory + "/test.db",
                SENKO_USD_PER_EUR="2",
            )
        )
        meter.current.set(meter.Trace("voice"))

    async def test_retry_and_usage(self) -> None:
        meter.begin("media", "gpt-6-luna")
        await meter.on_request(
            SimpleNamespace(headers={"x-stainless-retry-count": "1"})
        )
        meter.finish(
            SimpleNamespace(
                output=[SimpleNamespace(type="web_search_call")],
                usage=SimpleNamespace(
                    input_tokens=1000,
                    output_tokens=200,
                    input_tokens_details=SimpleNamespace(cached_tokens=500),
                    output_tokens_details=SimpleNamespace(
                        reasoning_tokens=150
                    ),
                ),
            )
        )

        with meter.database() as db:
            rows: list[tuple] = db.execute(
                "SELECT event,retry,usd,eur FROM calls ORDER BY rowid"
            ).fetchall()
        self.assertEqual(rows[0][0], rows[1][0])
        self.assertIsNone(rows[0][2])
        self.assertEqual(rows[1][1], 1)
        self.assertAlmostEqual(rows[1][2], 0.010155)
        self.assertAlmostEqual(rows[1][3], 0.0050775)

    async def test_daily_mcp_limit_is_atomic_and_resets_locally(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        from datetime import date

        self.enterContext(patch.dict(os.environ, SENKO_MCP_DAILY_TOKENS="100"))

        def reserve(index: int) -> bool:
            meter.current.set(meter.Trace("account"))
            try:
                meter.begin("triage", "gpt-6-luna", inputs=30, outputs=20)
                return True
            except meter.BudgetExceeded:
                return False

        with patch.object(meter, "today", return_value=date(2026, 12, 12)):
            with ThreadPoolExecutor(max_workers=4) as executor:
                self.assertEqual(sum(executor.map(reserve, range(8))), 2)
            self.assertFalse(meter.allowed("account"))
            self.assertTrue(meter.allowed("bot"))

            with meter.database() as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM notices").fetchone()[0], 1
                )

        with patch.object(meter, "today", return_value=date(2026, 12, 13)):
            self.assertTrue(meter.allowed("account"))

    async def test_actual_usage_replaces_reservation_and_direct_overrun_stays_available(
        self,
    ) -> None:
        self.enterContext(patch.dict(os.environ, SENKO_MCP_DAILY_TOKENS="100"))
        meter.current.set(meter.Trace("account"))
        meter.begin("triage", "gpt-6-luna", inputs=80, outputs=20)
        meter.finish(
            SimpleNamespace(
                usage=SimpleNamespace(
                    input_tokens=20,
                    output_tokens=5,
                    input_tokens_details=SimpleNamespace(cached_tokens=10),
                )
            )
        )
        self.assertTrue(meter.allowed("account", 75))
        self.assertFalse(meter.allowed("account", 76))

        with patch.dict(os.environ, SENKO_MONTHLY_EUR="0"):
            self.assertFalse(meter.allowed("scheduler"))
            meter.current.set(meter.Trace("bot"))
            meter.begin("media", "gpt-6-luna", inputs=100000)
            self.assertTrue(meter.allowed("voice"))

    def test_write_lifetimes_are_exclusive(self) -> None:
        meter.begin("dialogue", "gpt-6-luna")
        meter.finish(
            SimpleNamespace(
                usage=SimpleNamespace(
                    input_tokens=12000,
                    output_tokens=0,
                    input_tokens_details=SimpleNamespace(
                        cached_tokens=4000,
                        cache_write_tokens=7000,
                        cache_write_tokens_details={
                            "ttl_30m_tokens": 5000,
                            "ttl_12h_tokens": 2000,
                        },
                    ),
                )
            )
        )

        with meter.database() as db:
            self.assertAlmostEqual(
                db.execute("SELECT usd FROM calls").fetchone()[0], 0.001265
            )

    def test_week_projection_and_joined_audio_timing(self) -> None:
        from contextlib import redirect_stdout
        from datetime import date
        from io import StringIO
        from core.usage_report import report

        with meter.database() as db:
            for day in range(1, 8):
                db.execute(
                    "INSERT INTO calls(day,source,event,eur) VALUES(?,?,?,?)",
                    (f"2026-12-0{day}", "voice", str(day), 0.25),
                )

            db.execute("INSERT INTO playback VALUES('response','7',8.5)")
            db.execute(
                "INSERT INTO delays VALUES('2026-12-07','7','voice','cold','queue',50)"
            )

        output: StringIO = StringIO()
        with redirect_stdout(output):
            report(
                [
                    "speech_end event=7 monotonic=8.0 detected=8.5",
                    "audio_start response=response monotonic=9.0",
                    "audio_start response=response monotonic=10.0",
                ],
                date(2026, 12, 7),
                0.25,
            )

        self.assertIn("audio n median p95 (ms) 1 1000.0", output.getvalue())
        self.assertIn("endpoint n median p95 (ms) 1 500.0", output.getvalue())
        self.assertIn("30 day EUR forecast 7.5", output.getvalue())
        self.assertIn("minus billing 0.0", output.getvalue())

    def test_owner_midnight_rolls_over_usage_and_latency_on_utc_host(
        self,
    ) -> None:
        from datetime import date, datetime, timezone
        from zoneinfo import ZoneInfo

        utc: datetime = datetime(2026, 6, 30, 22, 30, tzinfo=timezone.utc)

        with (
            patch.dict(os.environ, SENKO_TIMEZONE="", TZ="UTC"),
            patch("core.clock.datetime") as clock,
        ):
            clock.now.side_effect = lambda zone: utc.astimezone(zone)
            self.assertEqual(meter.today(), date(2026, 7, 1))
            clock.now.assert_called_with(ZoneInfo("Europe/Berlin"))
            meter.mark("stt")
            meter.begin("dialogue", "gpt-6-luna")

            with meter.database() as db:
                self.assertEqual(
                    db.execute("SELECT day FROM calls").fetchone()[0],
                    "2026-07-01",
                )
                self.assertEqual(
                    db.execute("SELECT day FROM delays").fetchone()[0],
                    "2026-07-01",
                )

            with patch.dict(os.environ, SENKO_TIMEZONE="UTC"):
                self.assertEqual(meter.today(), date(2026, 6, 30))
