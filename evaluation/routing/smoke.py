# Перевіряємо локальний цикл діалогу з тимчасовим станом і доступом лише
# для читання.

"""Exercise the local Speaker loop with disposable state and a read-only policy."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from typing import Any

from core import meter
from core.components import types
from core.components.mode import ModeState
from core.routing import Route
from senko.models.speaker import Speaker
from tools.time import TimeTool


async def run(root: Path) -> None:
    with (
        patch.dict(
            os.environ,
            SENKO_LOCAL_TOOLS="read",
            SENKO_MEMORY_ROOT=str(root),
            SENKO_USAGE_DB=str(root / "usage.db"),
            SENKO_TEXT_ROOT=str(root),
            SENKO_HYBRID="1",
            OPENAI_API_KEY="disabled",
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
    ):
        (root / "test.txt").write_text("apple\npear\n")
        speaker: Speaker = Speaker()
        assert speaker.qwen
        speaker.memory.retrieve = AsyncMock()
        ModeState.silent = True

        await speaker.history.load()
        try:
            prompt: str
            tool: str
            for prompt, tool in (
                ("Котра зараз година в Берліні?", "time_now"),
                (
                    f"Прочитай перший рядок файлу {root}/test.txt.",
                    "filesystem_read_lines",
                ),
            ):
                trace: meter.Trace = meter.Trace("text")
                meter.activate(trace)
                await speaker.accept_input(prompt)
                await speaker.select(prompt, trace)
                assert speaker.route == Route.LOCAL, speaker.route

                try:
                    with patch.object(
                        TimeTool, "now", wraps=TimeTool.now
                    ) as clock:
                        await speaker.respond()
                        if tool == "time_now":
                            clock.assert_awaited_once_with("Europe/Berlin")
                except Exception:
                    print(speaker.history._history[-1])
                    raise

                items: list[Any] = speaker.history._history[-2]
                print(
                    [
                        (i.get("name"), i.get("content", i.get("output")))
                        for i in items
                    ]
                )
                if tool != "time_now":
                    assert any(i.get("name") == tool for i in items)
                    outputs: list[str] = [
                        i["output"]
                        for i in items
                        if i.get("type") == "function_call_output"
                    ]
                    assert (
                        outputs
                        and json.loads(json.loads(outputs[0])["result"])[
                            "text"
                        ]
                        == "apple\n"
                    ), items
                    assert (
                        "apple" in items[-1]["content"]
                        and "pear" not in items[-1]["content"]
                    ), items
                assert items[-1].get("role") == "assistant"
                assert "<think>" not in str(items)
        finally:
            await speaker.qwen.client.close()
            await speaker.client.close()
            await speaker.history.close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))
