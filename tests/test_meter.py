import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import meter


class MeterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        directory: str = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, SENKO_USAGE_DB=directory + "/test.db", SENKO_USD_PER_EUR="2"))
        meter.current.set(meter.Trace("voice"))

    async def test_retry_and_usage(self) -> None:
        meter.begin("media", "gpt-6-luna")
        await meter.on_request(SimpleNamespace(headers={"x-stainless-retry-count": "1"}))
        meter.finish(SimpleNamespace(output=[SimpleNamespace(type="web_search_call")], usage=SimpleNamespace(
            input_tokens=1000, output_tokens=200, input_tokens_details=SimpleNamespace(cached_tokens=500),
            output_tokens_details=SimpleNamespace(reasoning_tokens=150))))
        with meter.database() as db:
            rows: list[tuple] = db.execute("SELECT event,retry,usd,eur FROM calls ORDER BY rowid").fetchall()
        self.assertEqual(rows[0][0], rows[1][0])
        self.assertIsNone(rows[0][2])
        self.assertEqual(rows[1][1], 1)
        self.assertAlmostEqual(rows[1][2], .010155)
        self.assertAlmostEqual(rows[1][3], .0050775)
