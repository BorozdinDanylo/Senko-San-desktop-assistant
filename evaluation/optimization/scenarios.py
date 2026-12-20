# Порівнюємо варіанти запитів на штучних даних. Запуск може спричинити
# витрати на API.

"""Opt-in paid A/B benchmark. Only generated test data and simulated tools leave this process."""

import argparse
import asyncio
import base64
import json
import os
import struct
import tempfile
from time import monotonic
from typing import Any
import zlib

from dotenv import dotenv_values
from openai import AsyncOpenAI
from openai.types.responses import ResponseInputParam

from core import meter
from core.components.window import Window
from core.telegram.triage import DECIDE
from senko import SENKO_MODEL_NAME, SENKO_REASONING_MODE


def red_fixture() -> str:
    def chunk(key: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + key
            + data
            + struct.pack(">I", zlib.crc32(key + data))
        )

    png: bytes = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 128, 128, 8, 2, 0, 0, 0))
        + chunk(
            b"IDAT", zlib.compress((b"\x00" + b"\xff\x00\x00" * 128) * 128)
        )
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode()


async def run(
    client: AsyncOpenAI, case: str, compact: bool, question: str, expected: str
) -> None:
    trace: meter.Trace = meter.Trace(
        "account" if case == "telegram" else "text"
    )
    meter.current.set(trace)
    history: list[ResponseInputParam] = [
        [
            {
                "role": "developer",
                "content": "Answer the last question only. Respect the requested format.",
            }
        ],
        [
            {
                "role": "user",
                "content": "Project Neptune's launch code is N-4527. Remember it for the next task.",
            }
        ],
    ]

    for i in range(32):
        history.append(
            [
                {
                    "role": "user",
                    "content": f"Archive #{i}. "
                    + "Unrelated example notes. " * 80,
                },
                {"role": "assistant", "content": "Recorded."},
            ]
        )

    history.append([{"role": "user", "content": question}])
    messages: ResponseInputParam = (
        Window().select(history, [], "", 0, 240000)[0]
        if compact
        else [message for turn in history for message in turn]
    )
    kwargs: dict[str, Any] = {"reasoning": SENKO_REASONING_MODE}

    if case == "telegram":
        kwargs["instructions"] = DECIDE
        if compact:
            messages = history[-1]
            kwargs["reasoning"] = {"effort": "none"}
    if case == "attachment":
        messages[-1] = {
            "role": "user",
            "content": [
                {"type": "input_text", "text": question},
                {
                    "type": "input_image",
                    "image_url": red_fixture(),
                    "detail": "low",
                },
            ],
        }

    if case == "tools":
        kwargs["tools"] = [
            {
                "type": "function",
                "name": "lookup",
                "description": "Get value of a key.",
                "parameters": {
                    "type": "object",
                    "properties": {"key": {"type": "string"}},
                    "required": ["key"],
                    "additionalProperties": False,
                },
            }
        ]
    looked_up: list[str] = []
    started: float = monotonic()
    first: float | None = None
    answer: str = ""

    for index in range(3):
        trace.round = index
        meter.begin(case, SENKO_MODEL_NAME, inputs=16000, outputs=512)
        stream: Any = await client.responses.create(
            model=SENKO_MODEL_NAME,
            input=messages,
            stream=True,
            store=False,
            max_output_tokens=512,
            **kwargs,
        )
        response: Any = None

        async with stream:
            event: Any
            async for event in stream:
                if (
                    event.type == "response.output_text.delta"
                    and first is None
                ):
                    first = monotonic() - started
                if event.type in {"response.completed", "response.incomplete"}:
                    response = event.response

        if response is None:
            raise ValueError("Missing completion")
        meter.finish(response)
        if response.status != "completed":
            raise ValueError("Incomplete benchmark response")
        calls: list[Any] = [
            item for item in response.output if item.type == "function_call"
        ]
        if not calls:
            answer = response.output_text.strip()
            break

        for call in calls:
            key: str = json.loads(call.arguments)["key"]
            looked_up.append(key)
            messages.extend(
                [
                    {
                        "type": "function_call",
                        "call_id": call.call_id,
                        "name": call.name,
                        "arguments": call.arguments,
                    },
                    {
                        "type": "function_call_output",
                        "call_id": call.call_id,
                        "output": {"A": "37", "B": "14"}[key],
                    },
                ]
            )

    elapsed: float = monotonic() - started
    with meter.database() as db:
        row: tuple = db.execute(
            "SELECT sum(input),sum(cached),sum(output),sum(eur) FROM calls WHERE event=?",
            (trace.event,),
        ).fetchone()

    correct: bool = answer == expected and (
        case != "tools" or sorted(looked_up) == ["A", "B"]
    )
    print(
        case,
        "compact" if compact else "full",
        correct,
        round(elapsed, 3),
        round(first or 0, 3),
        *row,
        looked_up,
        flush=True,
    )


async def main() -> None:
    cases: dict[str, tuple[str, str]] = {
        "command": ("Return only the sum 14 + 5", "19"),
        "resume": ("Continue Neptune. Return only the launch code.", "N-4527"),
        "telegram": (
            '{"chat_id":11,"sender_id":22,"text":"Should I cancel the contract today? I need your decision."}',
            "1",
        ),
        "attachment": (
            "Which color is the image? Return only lowercase English color name.",
            "red",
        ),
        "tools": (
            "Use lookup once each for A and B. Return only the numeric sum.",
            "51",
        ),
    }

    with tempfile.TemporaryDirectory() as folder:
        os.environ["SENKO_USAGE_DB"] = folder + "/bench.db"
        async with AsyncOpenAI(
            api_key=dotenv_values(".env").get("OPENAI_API_KEY"),
            base_url="https://api.openai.com/v1",
            timeout=30,
            max_retries=0,
        ) as client:
            for case, (question, expected) in cases.items():
                for compact in (False, True):
                    await run(client, case, compact, question, expected)


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Send paid synthetic requests to OpenAI",
    )
    parser.parse_args()
    asyncio.run(main())
