# Для вимірювання використовуємо готовий запис і приглушений потік
# PortAudio.

"""Opt-in test using a system recording and a muted PortAudio stream. No microphone."""

import argparse
import asyncio
import logging
import os
from pathlib import Path
import tempfile
from time import monotonic
from typing import Any

from dotenv import dotenv_values
from openai import AsyncOpenAI

from audio.input import MAX_SILENT_LENGTH
from audio.output import Player
from core import meter
from core.components.mode import ModeState
from core.memory.service import MemoryService
from core.models import LocalModels
from core.speech import SpeechService
from senko import SENKO_MODEL_NAME, SENKO_REASONING_MODE
from senko_client.components import Queues
from senko_protocol.enum import RuntimeMode


async def run(client: AsyncOpenAI, voice: Any, root: Path) -> None:
    player: Player = Player()
    player.volume = 0
    player.start()
    memory: MemoryService = MemoryService()
    memory.root = root
    memory.database = root / "index.db"
    (root / "audio.md").write_text("# Test\nFront center speaker.")
    models: LocalModels = LocalModels(memory)
    audio: bytes = Path("/usr/share/sounds/alsa/Front_Center.wav").read_bytes()

    try:
        for phase in ("cold", "rewake", "active"):
            if phase == "rewake":
                ModeState.mode = RuntimeMode.SLEEP
                await models.transition(ModeState.mode)
                await asyncio.sleep(1)
            ModeState.mode = RuntimeMode.ACTIVE

            await models.transition(ModeState.mode)
            trace: meter.Trace = meter.Trace("voice")
            meter.activate(trace)
            await asyncio.sleep(1)
            end: float = monotonic()

            await asyncio.sleep(MAX_SILENT_LENGTH)
            tick: float = monotonic()
            text: str = await SpeechService.shared().transcribe(
                audio, encoded=True
            )
            stt: float = monotonic() - tick
            tick = monotonic()

            await memory.refresh()
            await memory.retrieve(text)
            retrieval: float = monotonic() - tick
            meter.begin(
                "benchmark", SENKO_MODEL_NAME, inputs=1024, outputs=128
            )
            stream: Any = await client.responses.create(
                model=SENKO_MODEL_NAME,
                reasoning=SENKO_REASONING_MODE,
                stream=True,
                store=False,
                instructions="Always answer with exactly one Ukrainian word: Готово.",
                input=text + memory.context,
                max_output_tokens=128,
            )
            first: float | None = None
            answer: str = ""

            async with stream:
                event: Any
                async for event in stream:
                    if event.type == "response.output_text.delta":
                        first = first or monotonic()
                        answer += event.delta
                    if event.type == "response.completed":
                        meter.finish(event.response)

            if first is None or answer.strip().rstrip(".") != "Готово":
                raise ValueError("Unexpected synthetic answer")
            tick = monotonic()
            wav: bytes = await voice.client.tts.convert(
                text="Готово.",
                reference_id=os.environ["SENKO_SAN_VOICE_ID"],
                model="s2.1-pro-free",
                format="wav",
            )
            print(
                phase,
                "end",
                end,
                "STT",
                stt,
                "memory",
                retrieval,
                "first delta",
                first - end,
                "first phrase",
                tick - end,
                "TTS",
                monotonic() - tick,
                flush=True,
            )
            player.receive_audio(phase, wav)
            await asyncio.wait_for(Queues.audio_queue.join(), 15)
    finally:
        await models.close()
        await player.stop()


async def main() -> None:
    config: dict[str, str | None] = dotenv_values(".env")
    for key in ("SENKO_SAN_API_KEY", "SENKO_SAN_VOICE_ID"):
        os.environ[key] = config[key] or ""

    from voice.model.senko import SenkoVoice

    voice: SenkoVoice = SenkoVoice()
    try:
        with tempfile.TemporaryDirectory() as folder:
            os.environ["SENKO_USAGE_DB"] = folder + "/bench.db"
            async with AsyncOpenAI(
                api_key=config["OPENAI_API_KEY"],
                base_url="https://api.openai.com/v1",
                timeout=30,
                max_retries=0,
            ) as client:
                await run(client, voice, Path(folder))
    finally:
        await voice.client.close()


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Use OpenAI and Fish Audio",
    )
    parser.parse_args()
    logging.basicConfig()
    logging.getLogger("audio.output").setLevel(logging.INFO)
    asyncio.run(main())
