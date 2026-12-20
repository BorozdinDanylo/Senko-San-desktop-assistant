# Черга зберігає ідентифікатор відповіді разом із даними для програвача.

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from audio.pcm import Playback


class Queues:
    audio_queue: asyncio.Queue[tuple[str, bytes | Playback]] = asyncio.Queue()
