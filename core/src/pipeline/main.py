# Точка входу Core запускає служби в одній групі асинхронних завдань.

from dotenv import load_dotenv

# Компоненти читають змінні середовища вже під час імпорту.
load_dotenv()

from core.components import Runtime
from tools import CodexTool
from core.components.modes import supervise_modes
from core.telegram.service import telegram_worker
from core.scheduler import scheduler_worker
from senko_protocol.lifecycle import run_until_stopped
import asyncio
from contextlib import AsyncExitStack
import logging


async def worker() -> None:
    runtime: Runtime = Runtime()

    async with AsyncExitStack() as receipts:
        try:
            async with asyncio.TaskGroup() as workers:
                workers.create_task(runtime.ipc.connection.wait_closed())
                workers.create_task(supervise_modes(runtime))
                workers.create_task(telegram_worker(resources=receipts))
                workers.create_task(scheduler_worker(resources=receipts))

        finally:
            try:
                await CodexTool.shutdown()
            finally:
                # Звільняємо ресурси навіть після збою зупинки Codex.
                await runtime.close()


def main() -> None:
    logging.basicConfig()
    logging.getLogger("voice.model").setLevel(logging.INFO)
    logging.getLogger("core.models").setLevel(logging.INFO)
    logging.getLogger("senko.models.speaker").setLevel(logging.INFO)
    logging.getLogger("core.components.types").setLevel(logging.INFO)
    asyncio.run(run_until_stopped(worker))


if __name__ == '__main__':
    main()
