# Мікрофон збирає кадри в репліку й визначає її кінець за тривалістю
# тиші.

from senko_client.components import Events
from senko_protocol.enum import MicrophoneActions
from threading import RLock
from senko_protocol.dbus import speech_end
from time import monotonic
from typing import Self, Literal
import sounddevice as sd
import numpy as np
import asyncio
import logging
import os


SAMPLE_RATE = 16_000
MIN_VOICED_SAMPLES: int = SAMPLE_RATE * 3 // 10

try:
    MAX_SILENT_LENGTH: float = float(
        os.getenv("SENKO_ENDPOINT_SECONDS", "0.6")
    )
    if not 0.3 <= MAX_SILENT_LENGTH <= 2:
        raise ValueError
except ValueError:
    MAX_SILENT_LENGTH = 0.6

MIN_VOLUME = -35
INTERRUPT_SECONDS: float = 2.0
MICROPHONE_RETRY_DELAY: float = 5.0
logger: logging.Logger = logging.getLogger(__name__)


def is_speaking(audio: np.ndarray) -> bool:
    rms = np.sqrt(np.mean(audio.astype(np.float64) ** 2))
    db = 20 * np.log10(max(rms, 1e-10))

    return db > MIN_VOLUME


class Microphone:
    singleton: Self | None = None

    def __new__(cls, *args: object, **kwargs: object) -> Self:
        if cls.singleton is None:
            obj: Self = object.__new__(cls)
            cls.singleton = obj
            return obj

        return cls.singleton

    def __init__(self) -> None:
        if getattr(self, "initialized", False):
            return

        self.start_silent_at: float = monotonic()
        self.stream: asyncio.Task[None] | None = None
        self.sound_buffer: list[np.ndarray] = []
        self.loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()

        self.recorded_samples: int = 0
        self.voiced_samples: int = 0
        self.silent_samples: int = 0
        self.interrupt_sent: bool = False

        self.recording_lock: RLock = RLock()
        self.push_to_talk: bool = False
        self.previous_status: bool = False
        self._status: bool = False
        self.active: bool = False

        self.initialized: Literal[True] = True

    @property
    def status(self) -> bool:
        return self._status

    async def set_status(self, action: MicrophoneActions) -> None:
        enabled: bool = action == MicrophoneActions.ON

        if action == MicrophoneActions.SWITCH:
            enabled = not self._status

        if self.push_to_talk:
            if not enabled:
                await self.finish_push_to_talk(restore=False)
            return

        if enabled:
            await self.start_streaming()
        else:
            await self.stop_streaming()

    async def toggle_push_to_talk(self) -> None:
        if not self.push_to_talk:
            with self.recording_lock:
                self.previous_status = self.status
                self.clear_recording()
                self.push_to_talk = True

            await self.start_streaming()
            return

        await self.finish_push_to_talk()

    async def finish_push_to_talk(
        self, *, restore: bool | None = None
    ) -> bool:
        """Submit the current manual recording once and leave recording mode."""
        if not self.push_to_talk:
            return False
        enabled: bool = self.previous_status if restore is None else restore
        audio: np.ndarray | None

        with self.recording_lock:
            audio = (
                np.concatenate(self.sound_buffer)
                if self.sound_buffer
                else None
            )
            self.clear_recording()
            self.start_silent_at = monotonic()
            self.push_to_talk = False
            # Якщо мікрофон був вимкнений, блокуємо обробники до повної
            # зупинки потоку.
            self._status = enabled

        if not enabled:
            await self.stop_streaming()
        if audio is not None:
            await Events.on_audio_complete.emit(audio)
        return audio is not None

    def sound_buffer_control(self, indata: np.ndarray, *_: object) -> None:
        with self.recording_lock:
            self.record_audio(indata)

    def record_audio(self, indata: np.ndarray) -> None:
        if not self._status:
            return

        audio_data: np.ndarray = indata[:, 0].copy()
        if not self.push_to_talk and self.silent_check(audio_data):
            return
        self.sound_buffer.append(audio_data)
        self.recorded_samples += len(audio_data)
        if (
            not self.silent_samples
            and not self.interrupt_sent
            and self.recorded_samples >= SAMPLE_RATE * INTERRUPT_SECONDS
        ):
            self.interrupt_sent = True
            asyncio.run_coroutine_threadsafe(
                Events.on_interrupt.emit(), self.loop
            )

    async def create_stream(self) -> None:
        while True:
            try:
                with sd.InputStream(
                    device="pipewire",
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    callback=self.sound_buffer_control,
                    blocksize=1600,  # приблизно 100 ms
                ):
                    self.start_silent_at = monotonic()
                    print("Stream Started")
                    self.active = True

                    await Events.on_microphone_changed.emit(self.status)
                    await asyncio.Event().wait()
            except sd.PortAudioError as error:
                logger.warning(
                    "Cannot open microphone: %s; retrying in %s seconds",
                    error,
                    MICROPHONE_RETRY_DELAY,
                )
            finally:
                self.clear_recording()
                if self.active:
                    self.active = False
                    await Events.on_microphone_changed.emit(self.status)

            await asyncio.sleep(MICROPHONE_RETRY_DELAY)

    def clear_recording(self) -> None:
        with self.recording_lock:
            self.sound_buffer.clear()
            self.recorded_samples = 0
            self.voiced_samples = 0
            self.silent_samples = 0
            self.interrupt_sent = False

    def silent_check(self, audio: np.ndarray) -> bool:
        """Consume idle/end frames. Count samples so callback jitter cannot cut a phrase."""
        if is_speaking(audio):
            self.start_silent_at = monotonic()
            self.voiced_samples += len(audio)
            self.silent_samples = 0
            return False

        if not self.voiced_samples:
            # Зберігаємо один тихий кадр перед початком мовлення, щоб не
            # зрізати слабкі приголосні.
            self.sound_buffer[:] = [audio]
            return True

        self.silent_samples += len(audio)
        if self.silent_samples < SAMPLE_RATE * MAX_SILENT_LENGTH:
            return False

        if self.voiced_samples >= MIN_VOICED_SAMPLES:
            speech_end.set(self.start_silent_at)
            # Whisper потрібні паузи всередині фрази й ще 100 мс після
            # її завершення.
            recording: np.ndarray = np.concatenate(self.sound_buffer)
            end: int = (
                len(recording)
                - self.silent_samples
                + len(audio)
                + SAMPLE_RATE // 10
            )
            asyncio.run_coroutine_threadsafe(
                Events.on_audio_complete.emit(recording[:end]),
                self.loop,
            )
        self.clear_recording()
        self.sound_buffer.append(audio)
        return True

    async def start_streaming(self) -> None:
        if self.stream is not None and not self.stream.done():
            return

        self.start_silent_at = monotonic()
        print("Start Streaming...")
        self.stream = asyncio.create_task(self.create_stream())
        self._status = True

        await Events.on_microphone_changed.emit(True)

    async def stop_streaming(self) -> None:
        if self.stream is None:
            return

        self.stream.cancel()

        try:
            await self.stream
        except asyncio.CancelledError:
            pass
        finally:
            self.stream = None
            self.clear_recording()
            self._status = False
            await Events.on_microphone_changed.emit(False)


__all__ = ["Microphone"]
