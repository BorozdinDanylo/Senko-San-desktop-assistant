# Відтворюємо запис і вимірюємо затримку до повернення звуку клієнту.

"""Run with python -m evaluation.routing.desktop_latency. No live audio devices."""

import argparse
import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from functools import partial
import io
import logging
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import AsyncMock, patch

import av
import numpy as np
import sounddevice as sd

from audio.input import Microphone, SAMPLE_RATE
from core import meter
from core.components import Events, Queues, types
from core.components.mode import ModeState
from core.ipc import CoreIPC
from core.speech import SpeechService
from core.usage_report import report
from evaluation.routing.voice_latency import QUERIES
from listener.whisper.stt import SpeechToText
from senko.models.speaker import Speaker
from senko_client.components import Queues as DesktopQueues
from senko_client.ipc import DesktopIPC
from senko_protocol.dbus import BusClient
from senko_protocol.enum import RuntimeMode
from senko_protocol.typing import AudioArray
from tests.dbus_support import PrivateDaemon
from voice.model.senko import SenkoVoice


class Output:
    """Run the actual player callback every 10 ms into memory, with zero device latency."""

    def __init__(
        self,
        audible: list[float],
        *,
        samplerate: int,
        channels: int,
        dtype: str,
        callback: Callable[[AudioArray, int, object, object], None],
    ) -> None:
        self.samples: AudioArray = np.zeros(
            (samplerate // 100, channels), dtype=dtype
        )
        self.callback: Callable[[AudioArray, int, object, object], None] = (
            callback
        )
        self.audible: list[float] = audible
        self.active: bool = False
        self.closed: bool = False
        self.handle: asyncio.Handle | None = None

    def start(self) -> None:
        self.active = True
        self.render()

    def render(self) -> None:
        try:
            self.callback(self.samples, len(self.samples), None, None)
        except sd.CallbackStop, sd.CallbackAbort:
            self.active = False

        if not self.audible and np.mean(self.samples**2) > 10**-4.5:
            self.audible.append(monotonic())
        if self.active:
            self.handle = asyncio.get_running_loop().call_later(
                0.01, self.render
            )

    def abort(self) -> None:
        self.active = False
        if self.handle:
            self.handle.cancel()

    def close(self) -> None:
        self.abort()
        self.closed = True


async def replay(
    mic: Microphone, samples: AudioArray, received: asyncio.Event
) -> float:
    """Feed frames in real time, including enough silence for any configured endpoint."""
    size: int = SAMPLE_RATE // 10
    data: AudioArray = np.pad(samples, (size, 22 * size))
    target: float = monotonic()
    offset: int

    for offset in range(0, len(data) - size + 1, size):
        target += 0.1
        await asyncio.sleep(max(0, target - monotonic()))
        if received.is_set():
            break
        mic.sound_buffer_control(data[offset : offset + size, None])

    await asyncio.wait_for(received.wait(), 2)
    return mic.start_silent_at


async def tone(text: str) -> AsyncIterator[bytes]:
    """Offline wiring check only. No weights or external services required."""
    yield np.full(2400, 2048, dtype="<i2").tobytes()


def decode(wav: bytes) -> AudioArray:
    resampler: av.AudioResampler = av.AudioResampler(
        format="flt", layout="mono", rate=SAMPLE_RATE
    )
    with av.open(io.BytesIO(wav)) as source:
        blocks: list[AudioArray] = [
            out.to_ndarray().ravel()
            for frame in source.decode(audio=0)
            for out in resampler.resample(frame)
        ]

    blocks.extend(out.to_ndarray().ravel() for out in resampler.resample(None))
    return np.concatenate(blocks)


async def run(root: Path, check: bool) -> None:
    audible: list[float] = []
    events: io.StringIO = io.StringIO()
    received: asyncio.Event = asyncio.Event()

    async def arrival(audio: AudioArray) -> None:
        received.set()

    async with AsyncExitStack() as stack:
        stack.enter_context(
            patch.dict(
                os.environ,
                SENKO_HYBRID="1",
                SENKO_LOCAL_TOOLS="read",
                SENKO_TEXT_ROOT="",
                SENKO_CODEX_ROOT="",
                SENKO_MEMORY_ROOT=str(root / "notes"),
                SENKO_MEMORY_DATABASE=str(root / "index"),
                SENKO_MEMORY_MODEL=str(root / "absent"),
                SENKO_USAGE_DB=str(root / "usage.db"),
                SENKO_TTS_PROVIDER="voicestudio",
                OPENAI_API_KEY="disabled",
            )
        )

        if check:
            key: Path = root / "key"
            key.write_text("test-only")
            os.environ["SENKO_KEY_FILE"] = str(key)
        stack.enter_context(
            patch.multiple(
                types,
                HISTORY_DB_PATH=root / "history.db",
                MAIN_MEMORIES_PATH=root / "absent",
                NOTES_TO_NEXT_START_PATH=root / "absent",
            )
        )
        stack.enter_context(
            patch.object(
                meter, "begin", side_effect=AssertionError("paid route")
            )
        )
        stack.enter_context(
            patch.object(sd, "OutputStream", new=partial(Output, audible))
        )
        stack.enter_context(
            patch.object(
                sd, "InputStream", side_effect=AssertionError("live recording")
            )
        )
        stack.enter_context(patch.object(sd, "stop"))
        name: str

        for name in ("senko_protocol.dbus", "audio.pcm"):
            logger: logging.Logger = logging.getLogger(name)
            handler: logging.StreamHandler[io.StringIO] = (
                logging.StreamHandler(events)
            )
            stack.callback(logger.setLevel, logger.level)
            logger.setLevel(logging.INFO)
            logger.addHandler(handler)
            stack.callback(logger.removeHandler, handler)

        daemon: PrivateDaemon = PrivateDaemon()
        stack.push_async_callback(daemon.close)
        await daemon.start()
        core: CoreIPC = CoreIPC()
        core.connection = BusClient(
            core.setup, core.cleanup, path=daemon.socket
        )
        stack.push_async_callback(core.close)
        core.start()
        await core.connection.wait_ready(5)
        ModeState.set(RuntimeMode.ACTIVE)
        mic: Microphone = Microphone()
        mic._status = True
        desktop: DesktopIPC = DesktopIPC(mic)
        desktop.connection = BusClient(
            desktop.setup, desktop.cleanup, path=daemon.socket
        )
        stack.push_async_callback(desktop.stop)
        desktop.connection.start()
        await desktop.connection.wait_ready(5)
        assert desktop.service
        desktop.mode = desktop.service.mode = RuntimeMode.ACTIVE
        Events.on_audio_receiving.subscribe(arrival)
        stack.callback(Events.on_audio_receiving.unsubscribe, arrival)

        speaker: Speaker = Speaker()
        assert speaker.qwen
        stack.push_async_callback(speaker.qwen.client.close)
        stack.push_async_callback(speaker.client.close)
        stack.push_async_callback(speaker.history.close)
        await speaker.history.load()
        recognizer: SpeechToText = SpeechToText()
        recognizer.qwen = speaker.qwen
        stt: SpeechService = SpeechService.shared()
        stack.push_async_callback(stt.close)
        voice: SenkoVoice = SenkoVoice(core.send_pcm)
        stack.push_async_callback(voice.close)
        assert voice.studio
        fixtures: list[AudioArray] = []

        if check:
            stack.enter_context(
                patch.object(
                    stt,
                    "transcribe",
                    new=AsyncMock(return_value="Котра зараз година?"),
                )
            )
            stack.enter_context(
                patch.object(voice.studio, "warm", new=AsyncMock())
            )
            stack.enter_context(patch.object(voice.studio, "stream", new=tone))
            fixtures.append(np.full(SAMPLE_RATE // 2, 0.2, dtype=np.float32))
        else:
            start: float = monotonic()
            await stt.warm()
            print("Whisper ready in", round(monotonic() - start, 3))
            start = monotonic()
            await voice.studio.warm()
            print("VoiceStudio ready in", round(monotonic() - start, 3))
            text: str
            for text in QUERIES:
                fixtures.append(decode(await voice.studio.wav(text)))
            voice.studio.recent.clear()

        durations: list[float] = []

        async with asyncio.TaskGroup() as group:
            workers: list[asyncio.Task[None]] = [
                group.create_task(recognizer.worker()),
                group.create_task(speaker.live()),
                group.create_task(voice.tts_worker()),
                group.create_task(desktop.player.play_audio()),
            ]

            try:
                fixture: AudioArray
                for fixture in fixtures:
                    audible.clear()
                    received.clear()
                    async with asyncio.timeout(90):
                        end: float = await replay(mic, fixture, received)
                        await Queues.audio_queue.join()
                        await Queues.text_analiz.join()
                        await Queues.tts_queue.join()
                        await DesktopQueues.audio_queue.join()

                    if not audible:
                        raise ValueError("No audible output")
                    durations.append(audible[0] - end)
                    print(
                        "Signal at",
                        round(durations[-1], 3),
                        "s",
                        [
                            item["content"]
                            for item in speaker.history._history[-2]
                            if "content" in item
                        ],
                    )
            finally:
                worker: asyncio.Task[None]
                for worker in workers:
                    worker.cancel()

        lines: list[str] = events.getvalue().splitlines()
        assert sum("speech_end " in line for line in lines) == len(
            durations
        ), lines
        assert sum("audio_start " in line for line in lines) >= len(
            durations
        ), lines
        report(lines, meter.today())
        print(
            "Signal > -45 dBFS, n",
            len(durations),
            "median",
            round(median(durations), 3),
            "max",
            round(max(durations), 3),
            "synthetic check" if check else "models",
        )


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate the bus and player with synthetic tones",
    )
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory), parser.parse_args().check))
