# Точка входу Desktop запускає клієнт і керує його завершенням.

from senko_client.client import Client
from senko_protocol.lifecycle import run_until_stopped
import asyncio
import logging


async def main() -> None:
    client: Client = Client()

    try:
        await client.start()
        await client.senko.connection.wait_closed()

    finally:
        await client.stop()


def run() -> None:
    logging.basicConfig()
    logging.getLogger("senko_protocol.dbus").setLevel(logging.INFO)
    logging.getLogger("audio.output").setLevel(logging.INFO)
    logging.getLogger("audio.pcm").setLevel(logging.INFO)
    print("Starting client")
    asyncio.run(run_until_stopped(main))


if __name__ == '__main__':
    run()
