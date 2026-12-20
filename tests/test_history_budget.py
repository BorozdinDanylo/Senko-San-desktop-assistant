# Перевіряємо добір історії за обмеженого бюджету токенів.

"""History must stay bounded across model calls and failed compaction."""

import asyncio
import os
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

import tiktoken

from core.components import types


class HistoryBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.addCleanup(self.directory.cleanup)
        self.enterContext(
            patch.dict(
                os.environ, SENKO_USAGE_DB=self.directory.name + "/usage.db"
            )
        )
        root: Path = Path(self.directory.name)
        prompt: Path = root / "prompt"
        prompt.write_text("Instructions", encoding="utf-8")
        paths: Any = patch.multiple(
            types,
            HISTORY_DB_PATH=root / "history.db",
            SYSTEM_SENKO_PROMPT=prompt,
            MAIN_MEMORIES_PATH=root / "missing",
            NOTES_TO_NEXT_START_PATH=root / "missing",
        )
        paths.start()
        self.addCleanup(paths.stop)
        self.history: types.History = types.History.__new__(types.History)
        self.history._encoding = tiktoken.get_encoding("o200k_base")
        self.create: AsyncMock = AsyncMock(
            return_value=SimpleNamespace(
                status="completed",
                output_text="Compact summary",
            )
        )
        self.history.summary_client = SimpleNamespace(
            responses=SimpleNamespace(create=self.create),
            close=AsyncMock(),
        )

        await self.history.load()
        self.addAsyncCleanup(self.history.close)

    async def rows(self) -> list[tuple[Any, ...]]:
        assert self.history._db is not None
        async with self.history._db.execute(
            "SELECT chunk_id, position, data FROM messages ORDER BY position"
        ) as cursor:
            return list(await cursor.fetchall())

    async def test_reasoning_is_neither_persisted_nor_loaded(self) -> None:
        reasoning: dict[str, Any] = {
            "type": "reasoning",
            "id": "rs_old",
            "summary": [],
            "encrypted_content": "ciphertext" * 1000,
        }

        await self.history.add(reasoning)
        self.assertEqual(await self.rows(), [])
        assert self.history._db is not None
        await self.history._db.execute(
            "INSERT INTO messages (chunk_id, position, data) VALUES (0, 0, ?)",
            (json.dumps(reasoning),),
        )
        await self.history._db.commit()
        other: types.History = types.History.__new__(types.History)
        other.summary_client = SimpleNamespace(close=AsyncMock())

        try:
            await other.load()
            self.assertFalse(
                any(item.get("type") == "reasoning" for item in other.get())
            )
            await other.add({"role": "user", "content": "Still writable"})
        finally:
            await other.close()

    async def test_api_failure_leaves_memory_and_database_unchanged(
        self,
    ) -> None:
        await self.history.add(
            {"role": "user", "content": "Important context" * 100}
        )
        before: str = json.dumps(self.history._history)
        rows: list[tuple[Any, ...]] = await self.rows()
        self.create.side_effect = RuntimeError("network unavailable")

        with patch.object(types, "COMPRESS_TO_SIZE", 10):
            with self.assertRaises(RuntimeError):
                await self.history.compressing()

        self.assertEqual(json.dumps(self.history._history), before)
        self.assertEqual(await self.rows(), rows)

    async def test_cancelled_summary_leaves_original_history(self) -> None:
        await self.history.add({"role": "user", "content": "Preserve me"})
        before: str = json.dumps(self.history._history)
        self.create.side_effect = asyncio.CancelledError()

        with patch.object(types, "COMPRESS_TO_SIZE", 10):
            with self.assertRaises(asyncio.CancelledError):
                await self.history.compressing()

        self.assertEqual(json.dumps(self.history._history), before)
        self.assertEqual(len(await self.rows()), 1)

    async def test_oversized_single_chunk_is_summarized_in_bounded_batches(
        self,
    ) -> None:
        content: str = "Дуже важлива пам’ять <|endoftext|>. " * 100
        await self.history.add({"role": "user", "content": content})
        with patch.multiple(
            types,
            MAX_TOKEN_SIZE=200,
            COMPRESS_TO_SIZE=100,
            SUMMARY_BATCH_CHARS=250,
        ):
            await self.history.prepare_request()

        self.assertGreater(self.create.await_count, 1)
        parts: list[str] = [
            call.kwargs["input"].split("\nNext history fragment:\n", 1)[1]
            for call in self.create.call_args_list
        ]
        self.assertTrue(all(len(part) <= 250 for part in parts))
        self.assertIn(content, json.loads("".join(parts))[0][0]["content"])
        self.assertEqual(self.history.get()[-1]["content"], "Compact summary")
        assert self.history._db is not None

        async with self.history._db.execute(
            "SELECT data FROM archive"
        ) as cursor:
            row: Any = await cursor.fetchone()
            self.assertEqual(json.loads(row[0])["content"], content)

        await self.history.add({"role": "user", "content": "After compaction"})
        self.assertEqual(len(await self.rows()), 2)

    async def test_incomplete_summary_is_not_saved(self) -> None:
        await self.history.add({"role": "user", "content": "Keep original"})
        self.create.return_value.status = "incomplete"
        before: str = json.dumps(self.history._history)

        with patch.object(types, "COMPRESS_TO_SIZE", 10):
            with self.assertRaises(ValueError):
                await self.history.compressing()

        self.assertEqual(json.dumps(self.history._history), before)
        self.assertEqual(len(await self.rows()), 1)

    async def test_failed_database_rewrite_restores_memory_and_original_rows(
        self,
    ) -> None:
        await self.history.add({"role": "user", "content": "Keep original"})
        before: str = json.dumps(self.history._history)
        assert self.history._db is not None

        with (
            patch.object(types, "COMPRESS_TO_SIZE", 10),
            patch.object(
                self.history._db,
                "executemany",
                side_effect=RuntimeError("write failure"),
            ),
        ):
            with self.assertRaises(RuntimeError):
                await self.history.compressing()

        self.assertEqual(json.dumps(self.history._history), before)
        self.assertEqual(len(await self.rows()), 1)

    async def test_token_split_preserves_unicode_and_respects_budget(
        self,
    ) -> None:
        text: str = "Український текст: привіт, світе! " * 20
        with patch.object(types, "SUMMARY_BATCH_TOKENS", 20):
            parts: list[str] = list(self.history._summary_parts(text))

        self.assertEqual("".join(parts), text)
        self.assertTrue(
            all(
                len(self.history._encoding.encode(part)) <= 20
                for part in parts
            )
        )

    async def test_compaction_retains_recent_complete_tool_pairs_and_startup_context(
        self,
    ) -> None:
        await self.history.add(
            {"role": "user", "content": "Old conversation. " * 500}
        )
        self.history._history.append([])
        self.history._chunk_id += 1
        await self.history.add(
            {
                "type": "function_call",
                "name": "inspect",
                "call_id": "recent",
                "arguments": "{}",
            }
        )
        await self.history.add(
            {
                "type": "function_call_output",
                "call_id": "recent",
                "output": "Verified",
            }
        )
        startup: types.ResponseInputParam = self.history._history[0]
        pair: types.ResponseInputParam = self.history._history[-1]

        with patch.multiple(
            types,
            MAX_TOKEN_SIZE=500,
            COMPRESS_TO_SIZE=200,
            SUMMARY_OUTPUT_TOKENS=20,
        ):
            await self.history.prepare_request()
        self.assertEqual(self.history._history[0], startup)
        self.assertEqual(self.history._history[-1], pair)
        self.assertLess(self.history.size(), 500)
