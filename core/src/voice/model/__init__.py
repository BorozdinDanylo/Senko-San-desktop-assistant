from typing import TypedDict
import os


SENKO_SAN_API_KEY = os.environ["SENKO_SAN_API_KEY"]
SENKO_SAN_VOICE_ID = os.environ["SENKO_SAN_VOICE_ID"]


class AudioDict(TypedDict):
    text: str
    audio: bytes
    generation: int
    response_id: str

