from senko_protocol.typing import AudioArray
from core.components.incoming import IncomingMessage
import asyncio


class Queues:
    audio_queue: asyncio.Queue[AudioArray] = asyncio.Queue[AudioArray]()
    transcription_queue: asyncio.Queue[str] = asyncio.Queue[str]()
    text_analiz: asyncio.Queue[str | IncomingMessage] = asyncio.Queue()
    tts_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()


