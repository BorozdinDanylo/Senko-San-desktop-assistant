# На тестовому індексі вимірюємо холодний запуск моделей і пошук.

"""Offline cold start and search benchmark. Use synthetic Markdown in a disposable index."""

import asyncio
import logging
import os
from core.models import LocalModels
from core.components.mode import ModeState
from senko_protocol.enum import RuntimeMode
from pathlib import Path
from statistics import median
import subprocess
import tempfile
from time import monotonic

from core.memory.service import MemoryService
from core.speech import SpeechService


def gpu(pids: set[int]) -> int:
    result: str = subprocess.check_output(
        [
            "nvidia-smi",
            "--query-compute-apps=pid,used_memory",
            "--format=csv,noheader,nounits",
        ],
        text=True,
    )
    return sum(
        int(used)
        for pid, used in (line.split(", ") for line in result.splitlines())
        if int(pid) in pids and used.isdecimal()
    )


async def main() -> None:
    speech: SpeechService = SpeechService.shared()
    memory: MemoryService = MemoryService()
    sample: bytes = Path(
        "/usr/share/sounds/alsa/Front_Center.wav"
    ).read_bytes()
    cases: dict[str, str] = {
        "desk": "Робочий стіл стоїть біля вікна.",
        "food": "На сніданок вівсянка.",
        "train": "Поїзд до Берліна відправляється о восьмій.",
        "sound": "Front center speaker.",
    }
    questions: list[str] = [
        "Де робочий стіл?",
        "Що на сніданок?",
        "Коли поїзд до Берліна?",
        "Front center",
    ]

    with tempfile.TemporaryDirectory() as folder:
        memory.root = Path(folder)
        memory.database = memory.root / "vectors.db"
        for key, value in cases.items():
            (memory.root / f"{key}.md").write_text(f"# {key}\n{value}")

        started: float = monotonic()
        peak_ram: int = 0
        peak_gpu: int = 0
        pids: set[int] = set()

        async def sample_usage() -> None:
            nonlocal peak_ram, peak_gpu
            while True:
                pids.update(
                    worker.process.pid
                    for worker in (speech, memory)
                    if worker.process
                )
                rss: int = 0
                for pid in pids:
                    try:
                        rss += (
                            int(
                                Path(f"/proc/{pid}/statm")
                                .read_text()
                                .split()[1]
                            )
                            * 4096
                        )
                    except FileNotFoundError:
                        pass

                peak_ram = max(peak_ram, rss)
                peak_gpu = max(peak_gpu, await asyncio.to_thread(gpu, pids))
                await asyncio.sleep(
                    5
                    if ModeState.mode == RuntimeMode.SLEEP
                    and os.getenv("SENKO_BENCH_SLEEP")
                    else 0.1
                )

        async def warm(worker: SpeechService | MemoryService) -> None:
            await worker.warm()
            assert worker.ready.is_set()
            print(
                type(worker).__name__,
                "ready seconds",
                round(monotonic() - started, 3),
            )

        ModeState.mode = RuntimeMode.ACTIVE
        sampler: asyncio.Task[None] = asyncio.create_task(sample_usage())

        try:
            await asyncio.gather(warm(speech), warm(memory))
            tick: float = monotonic()
            await memory.refresh()
            print("initial refresh seconds", monotonic() - tick)
            tick = monotonic()
            text: str = await speech.transcribe(sample, encoded=True)
            print(
                "speech",
                text,
                "device",
                memory.device,
                "STT seconds",
                monotonic() - tick,
            )
            hits: int = 0
            samples: list[float] = []

            for i in range(40):
                tick = monotonic()
                matches: list = await memory.search(
                    text if i == 0 and text else questions[(i - 1) % 4]
                )
                if i == 0:
                    print(
                        "startup through first retrieval seconds",
                        round(monotonic() - started, 3),
                    )
                samples.append(1000 * (monotonic() - tick))
                hits += int(
                    bool(matches)
                    and Path(matches[0]["path"]).stem
                    == list(cases)[(i - 1) % 4]
                )

            tick = monotonic()
            await speech.transcribe(sample, encoded=True)
            print("repeat STT seconds", monotonic() - tick)
            await asyncio.sleep(0.3)
            print(
                "top1",
                hits,
                "/40 median, p95 ms",
                round(median(samples), 3),
                round(sorted(samples)[37], 3),
            )

            if os.getenv("SENKO_BENCH_SLEEP"):
                models: LocalModels = LocalModels(memory)
                ModeState.mode = RuntimeMode.ACTIVE
                await models.transition(ModeState.mode)
                ModeState.mode = RuntimeMode.SLEEP

                await models.transition(ModeState.mode)
                await asyncio.sleep(30)
                ModeState.mode = RuntimeMode.SILENT

                await models.transition(ModeState.mode)
                assert memory.process and speech.process
                assert {memory.process.pid, speech.process.pid} == pids
                print("30 s PID reuse", pids)
                ModeState.mode = RuntimeMode.SLEEP
                tick = monotonic()

                await models.transition(ModeState.mode)
                assert models.timer
                await models.timer
                print("released after seconds", monotonic() - tick)
                await asyncio.sleep(max(0, 180 - (monotonic() - tick)))
                assert not memory.process and not speech.process
                assert not any(Path(f"/proc/{pid}").exists() for pid in pids)
                print("180 s sleep, all children gone")
                await models.close()
        finally:
            await asyncio.gather(memory.close(), speech.close())
            sampler.cancel()
            try:
                await sampler
            except asyncio.CancelledError:
                pass
            print(
                "peak RSS and GPU MiB",
                round(peak_ram / 2**20),
                peak_gpu,
                "remaining GPU MiB",
                gpu(pids),
            )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
