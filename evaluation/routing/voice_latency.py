"""Measure synthetic Ukrainian audio to first PCM on local GPU. No playback or paid client."""
import asyncio
from contextlib import aclosing
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter
from typing import Any

from core.routing import OFF, Qwen, Route
from core.speech import SpeechService
from senko.phrases import boundary
from voice.model.studio import VoiceStudio


QUERIES: tuple[str, ...] = (
    "Сенко, привіт! Як ти?",
    "Побажай мені гарного дня.",
    "Скажи щось приємне.",
    "Розкажи короткий жарт.",
)


async def measure() -> None:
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
        results: list[float] = []
        index: int
        for index in range(2 * len(fixtures)):
            start: float = perf_counter()
            query: str = await stt.transcribe(fixtures[index % len(fixtures)], encoded=True)
            stt_time: float = perf_counter() - start
            if not query:
                raise ValueError("Empty transcript")
            route: Route = await local.classify(query)
            if route != Route.LOCAL:
                print("Skipped", index, route)
                continue
            stream: Any = await local.client.responses.create(
                model=local.model, stream=True, temperature=0, max_output_tokens=128, extra_body=OFF,
                input=[{"role": "system", "content": prompt}, {"role": "user", "content": query}])
            text: str = ""
            event: Any
            async with stream:
                async for event in stream:
                    if event.type == "response.output_text.delta":
                        text += event.delta
                        if boundary(text, 40):
                            break
            phrase: float = perf_counter() - start
            prefix: str = text[:boundary(text, 40)]
            if not prefix.strip():
                raise ValueError("Empty reply")
            cached: bool = (voice.profile, prefix) in voice.recent
            async with aclosing(voice.stream(prefix)) as sound:
                if not await anext(sound):
                    raise ValueError("Empty PCM")
                elapsed: float = perf_counter() - start
            results.append(elapsed)
            print(index, "STT", round(stt_time, 3), "phrase", round(phrase, 3), "PCM", round(elapsed, 3),
                  "chars", len(prefix), "cached", cached, "heard", query, "reply", prefix)
            subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader"], check=True)
        print("n", len(results), "median", median(results), "max", max(results))
        subprocess.run(["free", "-m"], check=True)
    finally:
        await asyncio.gather(voice.close(), stt.close(), local.client.close())


if __name__ == "__main__":
    asyncio.run(measure())
