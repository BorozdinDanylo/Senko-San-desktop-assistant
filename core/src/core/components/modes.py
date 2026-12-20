# У режимі сну призупиняємо діалог і звук, залишаючи приймання фонових
# результатів.

"""Suspend audio/dialogue in sleep while preserving background result receivers."""

import asyncio
from argparse import Namespace
import gc
import logging
from pathlib import Path
import runpy
from uuid import uuid4
from typing import Any, TYPE_CHECKING

from core.components.mode import ModeState
from core.components.queues import Queues
from core.components.runtime import close_terminal
from core import meter
from core.routing import enabled
from core.models import LocalModels
from senko_protocol.enum import RuntimeMode
from senko_protocol.path import BASE_DIR

if TYPE_CHECKING:
    from core.components.runtime import Runtime


async def silent_tasks(
    path: Path = Path("/home/Senka/todo.md"),
    interval: float = 30,
    client: Any = None,
) -> None:
    from tools import CodexTool

    helper: dict[str, Any] = runpy.run_path(
        str(BASE_DIR / "skills/todo/scripts/tasks.py")
    )
    discovery_attempted: bool = enabled()
    attempted: str | None = None
    reviewed: set[str] = set()

    while True:
        try:
            await Queues.text_analiz.join()
            if ModeState.account_wake:
                await Queues.account.join()
                ModeState.account_wake = False
                if (
                    not enabled()
                    and not ModeState.background_pending
                    and not CodexTool.tasks
                    and Queues.text_analiz.empty()
                ):
                    await ModeState.request(RuntimeMode.SLEEP)
                    return
                ModeState.review_pending = False
                discovery_attempted = True

            if not meter.allowed("background"):
                if not ModeState.background_pending and not CodexTool.tasks:
                    await ModeState.request(RuntimeMode.SLEEP)
                await asyncio.sleep(interval)
                continue
            generation: int = ModeState.input_generation
            content: str | None = await asyncio.to_thread(helper["read"], path)
            if content is None:
                await asyncio.to_thread(
                    helper["operate"], Namespace(file=path, action="init")
                )
                content = await asyncio.to_thread(helper["read"], path)
            await Queues.text_analiz.join()
            if generation != ModeState.input_generation:
                continue

            if content is not None:
                tasks: dict[str, dict[str, str]] = helper["parse"](content)[1]
                if enabled():
                    reviews: list[str] = [
                        key
                        for key, task in tasks.items()
                        if key not in reviewed
                        and task.get("notes", "").startswith(
                            "telegram-review "
                        )
                        and task["status"] in ("pending", "in_progress")
                        and all(
                            tasks[d]["status"] == "completed"
                            for d in helper["dependencies"](task)
                        )
                    ]

                    if reviews and client:
                        from core.telegram.local import review

                        reviewed.add(reviews[0])
                        try:
                            await review(
                                client, reviews[0], tasks[reviews[0]]["notes"]
                            )
                        except Exception as error:
                            logging.getLogger(__name__).warning(
                                "Telegram draft pending (%s)",
                                type(error).__name__,
                            )

                        continue
                eligible: bool = any(
                    not task.get("notes", "").startswith("telegram-review ")
                    and task["status"] in ("pending", "in_progress")
                    and all(
                        tasks[dep]["status"] == "completed"
                        for dep in helper["dependencies"](task)
                    )
                    for task in tasks.values()
                )

                if CodexTool.tasks:
                    ModeState.set_work("codex")
                elif eligible and (not enabled() or attempted != content):
                    attempted = content
                    await Queues.text_analiz.put(
                        "Runtime mode: silent. Execute eligible authorized tasks from /home/Senka/todo.md. "
                        "Use the todo skill; mark verified work completed, preserve it for reporting. "
                        "Record blockers instead of repeatedly retrying. Current todo.md:\n"
                        + content
                    )
                    await Queues.text_analiz.join()
                elif not discovery_attempted:
                    discovery_attempted = True
                    await Queues.text_analiz.put(
                        "Runtime mode: silent. No eligible TODO work remains. Make one attempt to identify "
                        "concrete useful work within existing authorization and context. Use the todo skill "
                        "to record it, set runtime_set_work_goal, and execute if eligible. Avoid duplicate "
                        "or invented busywork. If nothing actionable is available, preserve blockers/results "
                        "and finish; the runtime will sleep. Current todo.md:\n"
                        + content
                    )
                    await Queues.text_analiz.join()
                elif not ModeState.background_pending:
                    await ModeState.request(RuntimeMode.SLEEP)
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).warning(
                "Cannot read todo store: %s", error
            )
            if not CodexTool.tasks and not ModeState.background_pending:
                await ModeState.request(RuntimeMode.SLEEP)

        if CodexTool.tasks and ModeState.activity == "idle":
            ModeState.set_work("codex")
        await asyncio.sleep(interval)


async def supervise_modes(runtime: Runtime) -> None:
    models: LocalModels = LocalModels(getattr(runtime.senko, "memory", None))
    try:
        await run_modes(runtime, models)
    finally:
        await models.close()


async def run_modes(runtime: Runtime, models: LocalModels) -> None:
    await runtime.senko.history.load()

    # Історію читаємо один раз. Після зміни режиму перебудовуємо лише
    # набір активних завдань.
    while True:
        ModeState.changed.clear()
        mode: RuntimeMode = ModeState.mode
        await models.transition(mode)
        ModeState.silent = mode == RuntimeMode.SILENT

        await runtime.senko.update_content(
            "user", f"Runtime mode changed to {mode.value}."
        )
        if mode == RuntimeMode.SLEEP:
            await close_terminal()
        if mode == RuntimeMode.SLEEP and hasattr(
            runtime.senko.history, "release_tokenizer"
        ):
            runtime.senko.history.release_tokenizer()
            gc.collect()
        jobs: list[asyncio.Task[None]] = []

        try:
            if mode != RuntimeMode.SLEEP:
                jobs.append(asyncio.create_task(runtime.senko.live()))
                if hasattr(runtime.senko, "client") and hasattr(
                    runtime.senko, "memory"
                ):
                    from core.telegram.triage import worker

                    jobs.append(
                        asyncio.create_task(
                            worker(
                                getattr(runtime.senko, "qwen", None)
                                or runtime.senko.client,
                                runtime.senko.memory,
                            )
                        )
                    )
                if hasattr(runtime.senko, "memory"):
                    jobs.append(
                        asyncio.create_task(runtime.senko.memory.watch())
                    )

                if mode == RuntimeMode.ACTIVE:
                    from listener.whisper.stt import SpeechToText

                    runtime.stt = SpeechToText()
                    runtime.stt.qwen = getattr(runtime.senko, "qwen", None)
                    jobs.extend(
                        [
                            asyncio.create_task(runtime.stt.worker()),
                            asyncio.create_task(runtime.voice.tts_worker()),
                            asyncio.create_task(runtime.voice.speak()),
                        ]
                    )
                    notice: str | None = ModeState.pending_voice
                    ModeState.pending_voice = None
                    if notice is not None and Queues.text_analiz.empty():
                        await Queues.tts_queue.put((uuid4().hex, notice))
                else:
                    jobs.append(
                        asyncio.create_task(
                            silent_tasks(client=runtime.senko.client)
                            if enabled()
                            else silent_tasks()
                        )
                    )

            # Прокидаємося як за зміни режиму, так і за дострокового
            # завершення будь-якого обробника.
            changed: asyncio.Task[bool] = asyncio.create_task(
                ModeState.changed.wait()
            )

            try:
                done: set[asyncio.Task[Any]]
                pending_jobs: set[asyncio.Task[Any]]
                done, pending_jobs = await asyncio.wait(
                    [changed, *jobs], return_when=asyncio.FIRST_COMPLETED
                )

                for job in done:
                    await job
            finally:
                changed.cancel()
                await asyncio.gather(changed, return_exceptions=True)
        finally:
            # Перед наступним режимом зупиняємо старі завдання й
            # очищаємо аудіочерги від попередньої репліки.
            job: asyncio.Task[None]
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await runtime.voice.stop_talking()
            queue: asyncio.Queue[Any]
            for queue in (Queues.audio_queue, Queues.tts_queue):
                while not queue.empty():
                    queue.get_nowait()
                    queue.task_done()
            runtime.stt = None
            if ModeState.mode == RuntimeMode.SLEEP:
                await close_terminal()
            gc.collect()
