# Порівнюємо кількість токенів до й після скорочення складових запиту.

"""Offline count of synthetic request components, excluding provider framing."""

import json
from typing import Any
from unittest.mock import patch

from core.components.window import Window, tokens
from core.telegram.service import TelegramService
from senko.models.speaker import api_schemas
from tools import Tool


def compare(label: str, original: object, compact: object) -> None:
    print(label, tokens(original), "->", tokens(compact))


if __name__ == "__main__":
    with patch.object(TelegramService, "current", None):
        compare(
            "No Telegram transport",
            Tool.tools_shamas,
            api_schemas(Tool.tools_shamas, False),
        )
    sample: dict[str, Any] = {
        "success": True,
        "result": "Перевірка пройшла успішно. " * 20,
    }
    compare(
        "Ukrainian tool output",
        json.dumps(sample),
        json.dumps(sample, ensure_ascii=False, separators=(",", ":")),
    )
    history: list[list[Any]] = [
        [{"role": "developer", "content": "Rules"}],
        [
            {
                "type": "function_call",
                "name": "lookup",
                "call_id": "test",
                "arguments": "{}",
            },
            {
                "type": "function_call_output",
                "call_id": "test",
                "output": "стан системи " * 800,
            },
        ],
        [{"role": "user", "content": "Дякую"}],
        [{"role": "user", "content": "Привіт"}],
    ]
    compare(
        "Older tool result in context",
        [item for chunk in history for item in chunk],
        Window().select(history, [], "", 0, 240000, recent=50000)[0],
    )
