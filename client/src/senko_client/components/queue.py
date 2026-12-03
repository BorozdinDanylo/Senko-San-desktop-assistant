import asyncio


class Queues:
    audio_queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
