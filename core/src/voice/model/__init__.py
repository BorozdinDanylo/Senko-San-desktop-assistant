# Спільна структура описує дані аудіо для голосових моделей.

from typing import TypedDict


class AudioDict(TypedDict):
    text: str
    audio: bytes
    generation: int
    response_id: str
