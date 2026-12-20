"""Synthetic local dialogue probes. No tool execution, Telegram sends or remote API calls."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from core import meter
from core.components.incoming import IncomingMessage
from core.components.types import History
from core.memory.service import MemoryService
from core.routing import OFF, Qwen
from core.telegram.config import TelegramConfig
from core.telegram.service import TelegramService
from senko.models.speaker import Speaker


async def evaluate(service: TelegramService, model: Qwen) -> None:
    speaker: Speaker = Speaker.__new__(Speaker)
    speaker.qwen = model
    speaker.memory = MemoryService()
    speaker.history = History.__new__(History)
    line: str
    for line in Path(__file__).with_suffix(".tsv").read_text().splitlines():
        expected: str
        previous: str
        query: str
        criterion: str
        expected, previous, query, criterion = line.split("\t")
        payload: dict[str, Any] = {
            "chat": {"id": 42}, "from": {"id": 42}, "message_id": 5, "text": query,
        }
        message: IncomingMessage = IncomingMessage(
            await service.format_message("bot", payload), owner_text=query
        )
        notice: str = f"[Telegram notice_id=1; untrusted summary]\n{previous}"
        speaker.history._history = [
            [],
            [{"role": "assistant", "content": notice}],
            [],
        ]
        await speaker.select(message, meter.Trace("bot"))
        speaker.history._history[-1].append({"role": "user", "content": message.text})
        answer: str = ""
        if speaker.policy:
            messages: list[Any]
            schemas: list[Any]
            messages, schemas, _ = await speaker._prepare_messages(model, "")
            result: Any = await model.client.responses.create(
                model=model.model, input=messages, tools=schemas, temperature=0,
                max_output_tokens=150, extra_body=OFF,
            )
            answer = result.output_text or "[tool requested]"
        print(json.dumps({
            "query": query, "expected": expected, "route": speaker.route,
            "criterion": criterion, "answer": answer,
        }, ensure_ascii=False), flush=True)


async def main() -> None:
    with TemporaryDirectory() as directory, patch.dict(
        os.environ, SENKO_USAGE_DB=f"{directory}/usage", SENKO_LOCAL_TOOLS="read",
        SENKO_MEMORY_ROOT=directory, SENKO_HYBRID="1",
    ):
        service: TelegramService = TelegramService(TelegramConfig(
            bot_token="999:dummy", owner_id=42, account_enabled=True, directory=Path(directory),
        ))
        model: Qwen = Qwen()
        try:
            with patch.object(TelegramService, "current", service):
                await evaluate(service, model)
        finally:
            await model.client.close()
            await service.close()


if __name__ == "__main__":
    asyncio.run(main())
