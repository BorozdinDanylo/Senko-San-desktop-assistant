# Вимірюємо час до появи першого блоку PCM у пам’яті без відтворення.

"""Measure first PCM in memory. No microphone, playback, remote APIs or Telegram transport."""

import asyncio
from contextlib import aclosing
from pathlib import Path
import subprocess
from time import perf_counter
from typing import Any

from core.routing import OFF, Qwen, Route
from core.speech import SpeechService
from senko.phrases import LOCAL_FIRST_CLAUSE, boundary
from voice.model.studio import VoiceStudio


async def run() -> None:
    voice: VoiceStudio = VoiceStudio()
    stt: SpeechService = SpeechService()
    local: Qwen = Qwen()

    try:
        try:
            await stt.warm()
        except ValueError, RuntimeError, OSError, asyncio.IncompleteReadError:
            print("Whisper unavailable")

        start: float = perf_counter()
        await voice.warm()
        print(
            "warmup",
            perf_counter() - start,
            "RVC",
            bool(voice.rvc),
            "Whisper",
            stt.ready.is_set(),
        )
        prompt: str = Path("local_prompt.md").read_text()
        query: str = "Сенко, привіт! Як ти?"
        index: int

        for index in range(6):
            background: asyncio.Task[Any] | None = None
            if index >= 3:
                background = asyncio.create_task(
                    local.background(
                        lambda: local.client.chat.completions.create(
                            model=local.model,
                            messages=[
                                {
                                    "role": "user",
                                    "content": "Підсумуй повідомлення. " * 60,
                                }
                            ],
                            max_tokens=128,
                            extra_body=OFF,
                        )
                    )
                )

                await asyncio.sleep(0.2)
            start = perf_counter()

            with local.foreground():
                assert await local.classify(query) == Route.LOCAL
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
                event: Any

                async with stream:
                    async for event in stream:
                        if event.type == "response.output_text.delta":
                            text += event.delta
                            if boundary(text, LOCAL_FIRST_CLAUSE):
                                break

                phrase: float = perf_counter() - start

            async with aclosing(
                voice.stream(text[: boundary(text, LOCAL_FIRST_CLAUSE)])
            ) as sound:
                assert await anext(sound)
                print(index, "phrase", phrase, "PCM", perf_counter() - start)

            if background:
                await background
            subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=memory.used",
                    "--format=csv,noheader",
                ]
            )
            subprocess.run(["free", "-m"])
    finally:
        await asyncio.gather(voice.close(), stt.close(), local.client.close())


if __name__ == "__main__":
    asyncio.run(run())
