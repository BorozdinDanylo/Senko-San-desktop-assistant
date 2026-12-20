# Окремий приклад запуску синтезу мовлення через Fish Audio.

"""Standalone Fish Audio demo."""

from dotenv import load_dotenv
import asyncio
import os


async def main() -> None:
    load_dotenv()
    if os.getenv("SENKO_TTS_PROVIDER", "fish") != "fish":
        raise SystemExit("Fish Audio demo disabled for local speech")

    from fishaudio.client import AsyncFishAudio
    from fishaudio.utils import play
    from voice.model.fish import convert, create_client

    client: AsyncFishAudio = create_client()

    try:
        audio: bytes = await convert(
            client,
            "Доброго ранку! Як твої справи? Я вже приготувала сніданок, тож давай потроху прокидайся.",
        )
        play(audio)
    finally:
        await client.close()


if __name__ == '__main__':
    asyncio.run(main())
