from dotenv import load_dotenv
load_dotenv()

from core.components import Runtime
from tools import CodexTool
from core.components.modes import supervise_modes
from core.telegram.service import telegram_worker
from core.scheduler import scheduler_worker
from senko_protocol.lifecycle import run_until_stopped
import asyncio
import logging


async def worker() -> None:
    runtime: Runtime = Runtime()

    try:
        async with asyncio.TaskGroup() as workers:
            workers.create_task(runtime.ipc.connection.wait_closed())
            workers.create_task(supervise_modes(runtime))
            workers.create_task(telegram_worker())
            workers.create_task(scheduler_worker())

    finally:
        try:
            await CodexTool.shutdown()
        finally:
            await runtime.close()


def main() -> None:
    logging.basicConfig()
    logging.getLogger("senko.models.speaker").setLevel(logging.INFO)
    logging.getLogger("core.components.types").setLevel(logging.INFO)
    asyncio.run(run_until_stopped(worker))


if __name__ == '__main__':
    main()
