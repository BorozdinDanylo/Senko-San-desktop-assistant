# У мережевому просторі VoiceStudio пересилаємо дані до локального
# сервера.

"""Private loopback bridge inside the VoiceStudio network namespace (Python 3.12)."""

import asyncio
import logging
import sys
from pathlib import Path

import uvicorn


async def copy(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        block: bytes
        while block := await reader.read(65536):
            writer.write(block)
            await writer.drain()
    finally:
        writer.close()


async def relay(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    upstream: asyncio.StreamReader
    target: asyncio.StreamWriter
    try:
        upstream, target = await asyncio.open_connection("127.0.0.1", 18642)
        await asyncio.gather(copy(reader, target), copy(upstream, writer))
    finally:
        writer.close()


async def main() -> None:
    server: uvicorn.Server = uvicorn.Server(
        uvicorn.Config(
            "main:app",
            host="127.0.0.1",
            port=18642,
            access_log=False,
            proxy_headers=False,
        )
    )
    task: asyncio.Task[None] = asyncio.create_task(server.serve())

    while not server.started and not task.done():
        await asyncio.sleep(0.05)
    if task.done():
        await task
        return

    from services import model_manager
    import torch

    # Діагностика сервера й тіла запитів не мають потрапляти до
    # постійного журналу.
    logging.disable(logging.CRITICAL)
    socket: Path = Path(sys.argv[1])

    async with await asyncio.start_unix_server(relay, path=socket):
        while model_manager.model is None and not task.done():
            await asyncio.sleep(0.05)
        if not task.done():
            parameter: torch.Tensor = next(model_manager.model.parameters())
            if (
                parameter.device.type != "cuda"
                or parameter.dtype != torch.float16
            ):
                server.should_exit = True
            else:
                socket.with_suffix(".cuda").touch()
        await task


if __name__ == "__main__":
    asyncio.run(main())
