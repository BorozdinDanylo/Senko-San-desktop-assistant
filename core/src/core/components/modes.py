"""Suspend audio/dialogue in sleep while preserving background result receivers."""
import asyncio
from argparse import Namespace
import gc
import logging
from pathlib import Path
import runpy
from typing import Any, TYPE_CHECKING

from core.components.mode import ModeState
from core.components.queues import Queues
from core.components.incoming import IncomingMessage
from senko_protocol.enum import RuntimeMode
from senko_protocol.path import BASE_DIR

if TYPE_CHECKING:
    from core.components.runtime import Runtime


async def silent_tasks(path: Path = Path("/home/Senka/todo.md"), interval: float = 30) -> None:
    from tools import CodexTool
    helper: dict[str, Any] = runpy.run_path(str(BASE_DIR / "skills/todo/scripts/tasks.py"))
    previous: str | None = None
    while True:
        try:
            await Queues.text_analiz.join()
            content: str | None = await asyncio.to_thread(helper["read"], path)
            if content is None:
                await asyncio.to_thread(helper["operate"], Namespace(file=path, action="init"))
            if content is not None:
                tasks: dict[str, dict[str, str]] = helper["parse"](content)[1]
                eligible: bool = any(
                    task["status"] in ("pending", "in_progress") and all(
                        tasks[dep]["status"] == "completed" for dep in helper["dependencies"](task)
                    ) for task in tasks.values()
                )
                if eligible and content != previous and not CodexTool.tasks:
                    previous = content
                    await Queues.text_analiz.put(
                        "Runtime mode: silent. Execute eligible authorized tasks from /home/Senka/todo.md. "
                        "Use the todo skill; mark verified work completed, preserve it for reporting. "
                        "Record blockers instead of repeatedly retrying. Current todo.md:\n" + content
                    )
                    await Queues.text_analiz.join()
                    continue
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).warning("Cannot read todo store: %s", error)
        await asyncio.sleep(interval)


async def supervise_modes(runtime: Runtime) -> None:
    await runtime.senko.history.load()
    while True:
        ModeState.changed.clear()
        mode: RuntimeMode = ModeState.mode
        ModeState.silent = mode == RuntimeMode.SILENT
        await runtime.senko.update_content("user", f"Runtime mode changed to {mode.value}.")
        jobs: list[asyncio.Task[None]] = []
        try:
            if mode != RuntimeMode.SLEEP:
                jobs.append(asyncio.create_task(runtime.senko.live()))
                if mode == RuntimeMode.ACTIVE:
                    from listener.whisper.stt import SpeechToText
                    runtime.stt = await asyncio.to_thread(SpeechToText)
                    jobs.extend([
                        asyncio.create_task(runtime.stt.worker()),
                        asyncio.create_task(runtime.voice.tts_worker()),
                        asyncio.create_task(runtime.voice.speak()),
                    ])
                else:
                    jobs.append(asyncio.create_task(silent_tasks()))
            changed: asyncio.Task[bool] = asyncio.create_task(ModeState.changed.wait())
            try:
                done: set[asyncio.Task[Any]]
                pending_jobs: set[asyncio.Task[Any]]
                done, pending_jobs = await asyncio.wait([changed, *jobs], return_when=asyncio.FIRST_COMPLETED)
                for job in done:
                    await job
            finally:
                changed.cancel()
                await asyncio.gather(changed, return_exceptions=True)
        finally:
            job: asyncio.Task[None]
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await runtime.voice.stop_talking()
            notifications: list[str | IncomingMessage] = []
            while not Queues.text_analiz.empty():
                pending: str | IncomingMessage = Queues.text_analiz.get_nowait()
                Queues.text_analiz.task_done()
                if isinstance(pending, IncomingMessage) or pending.startswith("[Background Codex Task"):
                    notifications.append(pending)
            for pending in notifications:
                Queues.text_analiz.put_nowait(pending)
            queue: asyncio.Queue[Any]
            for queue in (Queues.audio_queue, Queues.tts_queue):
                while not queue.empty():
                    queue.get_nowait()
                    queue.task_done()
            runtime.stt = None
            gc.collect()
