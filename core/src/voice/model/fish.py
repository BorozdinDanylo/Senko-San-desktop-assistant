# Перед створенням клієнта Fish Audio перевіряємо налаштування голосу й
# доступу.

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fishaudio.client import AsyncFishAudio


def create_client() -> AsyncFishAudio:
    from fishaudio.client import AsyncFishAudio

    if not os.getenv("SENKO_SAN_API_KEY") or not os.getenv(
        "SENKO_SAN_VOICE_ID"
    ):
        raise ValueError(
            "Fish Audio requires SENKO_SAN_API_KEY and SENKO_SAN_VOICE_ID"
        )
    return AsyncFishAudio(api_key=os.environ["SENKO_SAN_API_KEY"])


async def convert(client: AsyncFishAudio, text: str) -> bytes:
    return await client.tts.convert(
        text=text,
        reference_id=os.getenv("SENKO_SAN_VOICE_ID", ""),
        model="s2.1-pro-free",
        format="wav",
    )
