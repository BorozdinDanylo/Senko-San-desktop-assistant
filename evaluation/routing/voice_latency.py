# Вимірюємо затримку голосової відповіді з урахуванням фонового
# листування.

"""Measure synthetic Ukrainian audio to first PCM. No playback, paid client or Telegram connection."""

import argparse
import asyncio
from contextlib import aclosing
from dataclasses import dataclass
from math import ceil
import os
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any
from unittest.mock import AsyncMock, patch

from core import meter
from core.components.queues import Queues
from core.memory.service import MemoryService
from core.routing import OFF, Qwen, Route
from core.speech import SpeechService
from core.telegram.config import TelegramConfig
from core.telegram.local import process
from core.telegram.service import TelegramService
from core.telegram.triage import Delivery
from senko.phrases import LOCAL_FIRST_CLAUSE, boundary
from voice.model.studio import VoiceStudio


QUERIES: tuple[str, ...] = (
    "Сенко, привіт! Як ти?",
    "Побажай мені гарного дня.",
    "Скажи щось приємне.",
    "Розкажи короткий жарт.",
)


@dataclass(frozen=True)
class Result:
    stt: float
    first: float
    phrase: float
    pcm: float


async def correspondence(local: Qwen, directory: Path) -> None:
    service: TelegramService = TelegramService(
        TelegramConfig(
            owner_id=1, account_enabled=True, directory=directory / "inbox"
        )
    )
    try:
        # З’єднання не відкриваємо. Локальне правило дозволяє лише
        # оцінити повідомлення.
        memory: MemoryService = MemoryService()
        memory.search = AsyncMock(return_value=[])
        row: dict[str, Any] = dict(
            chat_id=2,
            sender_id=3,
            message_id=4,
            owner_id=1,
            text="Можемо перенести зустріч на завтра? Будь ласка, перевір розклад.",
            chat_type="private",
            received_at=0,
            delay=300,
        )
        later: dict[str, Any] = dict(
            row, message_id=5, received_at=120, text="Зручно об одинадцятій."
        )
        delivery: Delivery = Delivery(
            dict(row, messages=[row, later]),
            meter.Trace("account"),
            lambda _: None,
        )
        meter.activate(delivery.trace)

        with patch.object(TelegramService, "current", service):
            await process(local, memory, delivery)
    finally:
        service.inbox.close()
        await service.bot.close()


async def sample(
    local: Qwen,
    stt: SpeechService,
    voice: VoiceStudio,
    prompt: str,
    fixture: bytes,
) -> Result | None:
    start: float = perf_counter()
    interrupted: bool = bool(local.pending and not local.pending.done())
    with local.foreground():
        query: str = await stt.transcribe(fixture, encoded=True)
        stt_time: float = perf_counter() - start
        if not query:
            raise ValueError("Empty transcript")
        route: Route = await local.classify(query)
        if route != Route.LOCAL:
            print("Skipped", route)
            return None
        stream: Any = await local.client.responses.create(
            model=local.model,
            stream=True,
            temperature=0,
            max_output_tokens=128,
            extra_body=OFF,
            input=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": query},
            ],
        )
        text: str = ""
        first: float = 0.0
        event: Any

        async with stream:
            async for event in stream:
                if event.type == "response.output_text.delta" and event.delta:
                    if not text:
                        first = perf_counter() - start
                    text += event.delta
                    if boundary(text, LOCAL_FIRST_CLAUSE):
                        break

        phrase: float = perf_counter() - start
        prefix: str = text[: boundary(text, LOCAL_FIRST_CLAUSE)]
        if not prefix.strip():
            raise ValueError("Empty reply")
        cached: bool = (voice.profile, prefix) in voice.recent
        # Імітуємо роботу черги озвучення під час синтезу першої фрази.
        Queues.tts_queue.put_nowait(("sample", prefix))
        Queues.tts_queue.get_nowait()

    try:
        async with aclosing(voice.stream(prefix)) as sound:
            if not await anext(sound):
                raise ValueError("Empty PCM")
            elapsed: float = perf_counter() - start
    finally:
        Queues.tts_queue.task_done()

    print(
        "STT",
        round(stt_time, 3),
        "first",
        round(first, 3),
        "phrase",
        round(phrase, 3),
        "PCM",
        round(elapsed, 3),
        "chars",
        len(prefix),
        "cached",
        cached,
        "interrupted",
        interrupted,
        "heard",
        query,
        "reply",
        prefix,
    )
    return Result(stt_time, first, phrase, elapsed)


async def measure(directory: Path, background: bool) -> None:
    voice: VoiceStudio = VoiceStudio()
    stt: SpeechService = SpeechService()
    local: Qwen = Qwen()

    try:
        started: float = perf_counter()
        await stt.warm()
        await voice.warm()
        print("Warmup", perf_counter() - started, "RVC", bool(voice.rvc))
        prompt: str = Path("local_prompt.md").read_text()
        fixtures: list[bytes] = [await voice.wav(query) for query in QUERIES]
        label: str
        series: list[str] = ["first", "repeat"] + (
            ["background"] if background else []
        )

        for label in series:
            results: list[Result] = []
            fixture: bytes
            print("Series", label)

            for fixture in fixtures:
                async with asyncio.TaskGroup() as tasks:
                    if label == "background":
                        voice.recent.clear()
                        tasks.create_task(correspondence(local, directory))
                        await asyncio.sleep(0.2)
                    result: Result | None = await sample(
                        local, stt, voice, prompt, fixture
                    )
                    if result:
                        results.append(result)
                    subprocess.run(
                        [
                            "nvidia-smi",
                            "--query-gpu=memory.used",
                            "--format=csv,noheader",
                        ],
                        check=True,
                    )

            if results:
                stage: str
                for stage in ("stt", "first", "phrase", "pcm"):
                    values: list[float] = sorted(
                        getattr(item, stage) for item in results
                    )
                    print(
                        label,
                        stage,
                        "n",
                        len(values),
                        "p50",
                        round(median(values), 3),
                        "p95",
                        round(values[ceil(len(values) * 0.95) - 1], 3),
                    )
            subprocess.run(["free", "-m"], check=True)
    finally:
        await asyncio.gather(voice.close(), stt.close(), local.client.close())


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="Add an uncached pass with synthetic account traffic",
    )
    with (
        TemporaryDirectory() as root,
        patch.dict(
            os.environ,
            SENKO_MEMORY_ROOT=root,
            SENKO_USAGE_DB=str(Path(root) / "usage.db"),
            SENKO_HYBRID="1",
            SENKO_MCP_RULES='{"2":{"analyze_only":true}}',
            SENKO_ACCOUNT_TASKS="0",
            SENKO_ACCOUNT_SEND="0",
        ),
    ):
        asyncio.run(measure(Path(root), parser.parse_args().background))
