# Вимірюємо тривалість обміну повідомленнями через D-Bus.

"""Measure the actual private-daemon policy without touching the live bus."""

import asyncio
import json
from pathlib import Path
import statistics
import sys
import time
from typing import Any

from dbus_fast.aio import MessageBus
import psutil

PROJECT: Path = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))
from dbus_support import PrivateDaemon


async def measure() -> None:
    daemon: PrivateDaemon = PrivateDaemon()
    results: list[dict[str, Any]] = []
    try:
        for run in range(1, 4):
            started: float = time.perf_counter()
            await daemon.start()
            socket_seconds: float = time.perf_counter() - started
            bus: MessageBus = await MessageBus(
                bus_address=f"unix:path={daemon.socket}"
            ).connect()
            ready_seconds: float = time.perf_counter() - started
            bus.disconnect()
            await bus.wait_for_disconnect()
            await asyncio.sleep(5)
            assert daemon.process is not None
            process: psutil.Process = psutil.Process(daemon.process.pid)
            before: Any = process.cpu_times()
            window: float = time.perf_counter()

            await asyncio.sleep(15)
            elapsed: float = time.perf_counter() - window
            after: Any = process.cpu_times()
            memory: Any = process.memory_full_info()
            result: dict[str, Any] = {
                "run": run,
                "rss_mib": memory.rss / 2**20,
                "pss_mib": memory.pss / 2**20,
                "uss_mib": memory.uss / 2**20,
                "cpu_percent_one_core": (
                    (after.user + after.system) - (before.user + before.system)
                )
                / elapsed
                * 100,
                "socket_seconds": socket_seconds,
                "authenticated_ready_seconds": ready_seconds,
                "idle_window_seconds": elapsed,
            }
            results.append(result)
            print(json.dumps(result), flush=True)
            await daemon.stop()

        print(
            "MEAN",
            json.dumps(
                {
                    key: statistics.mean(result[key] for result in results)
                    for key in results[0]
                    if key != "run"
                }
            ),
            flush=True,
        )
    finally:
        await daemon.close()


if __name__ == "__main__":
    asyncio.run(measure())
