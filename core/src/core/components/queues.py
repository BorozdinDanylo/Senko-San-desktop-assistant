# Черги розділяють приймання аудіо, розпізнавання, діалог і синтез
# мовлення.

from senko_protocol.typing import AudioArray
from core.components.incoming import IncomingMessage
import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.telegram.triage import Delivery


class Queues:
    account: asyncio.Queue[Delivery] = asyncio.Queue()
    audio_queue: asyncio.Queue[AudioArray] = asyncio.Queue[AudioArray]()
    transcription_queue: asyncio.Queue[str] = asyncio.Queue[str]()
    text_analiz: asyncio.Queue[str | IncomingMessage] = asyncio.Queue()
    tts_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
