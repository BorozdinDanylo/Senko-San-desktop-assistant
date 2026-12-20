# Служба керує процесом розпізнавання й обміном даними з ним.

"""One serialized Whisper child shared by microphone and Telegram inputs."""

import asyncio
import json
import os
from pathlib import Path
import struct
import sys
import sysconfig
from typing import ClassVar


MAX_SPEECH_BYTES: int = 25 * 1024 * 1024


def worker_environment() -> dict[str, str]:
    environment: dict[str, str] = {**os.environ, "HF_HUB_OFFLINE": "1"}
    if (
        sys.platform == "linux"
        and environment.get("SENKO_WHISPER_DEVICE") != "cpu"
    ):
        nvidia: Path = Path(sysconfig.get_path("platlib")) / "nvidia"
        libraries: list[str] = [
            str(nvidia / package / "lib")
            for package in ("cublas", "cudnn", "cuda_nvrtc")
            if (nvidia / package / "lib").is_dir()
        ]

        if libraries:
            inherited: str = environment.get("LD_LIBRARY_PATH", "")
            if inherited:
                libraries.append(inherited)
            environment["LD_LIBRARY_PATH"] = os.pathsep.join(libraries)
    return environment


class SpeechService:
    current: ClassVar[SpeechService | None] = None

    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.lock: asyncio.Lock = asyncio.Lock()
        self.pending: set[asyncio.Task[str]] = set()
        self.ready: asyncio.Event = asyncio.Event()
        self.epoch: int = 0
        self.closing: int = 0

    @classmethod
    def shared(cls) -> SpeechService:
        if cls.current is None:
            cls.current = cls()
        return cls.current

    async def transcribe(self, audio: bytes, *, encoded: bool) -> str:
        if not audio or len(audio) > MAX_SPEECH_BYTES:
            raise ValueError("Speech input must contain at most 25 MiB")
        if not self.ready.is_set():
            return await self._exchange(audio, encoded)
        # Дочитуємо відповідь прогрітого процесу навіть після скасування
        # запиту, щоб зберегти межі кадрів.
        task: asyncio.Task[str] = asyncio.create_task(
            self._exchange(audio, encoded)
        )
        self.pending.add(task)
        task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    def _finished(self, task: asyncio.Task[str]) -> None:
        self.pending.discard(task)
        if not task.cancelled():
            task.exception()

    async def warm(self) -> None:
        await self._exchange(b"", False)

    async def _exchange(self, audio: bytes, encoded: bool) -> str:
        if self.closing:
            raise ValueError("Speech service is releasing resources")
        generation: int = self.epoch

        async with self.lock:
            if generation != self.epoch:
                raise ValueError("Speech request cancelled by mode transition")
            try:
                if (
                    self.process is not None
                    and self.process.returncode is not None
                ):
                    await self._terminate()
                if not audio and self.ready.is_set():
                    return ""

                if self.process is None:
                    self.process = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-m",
                        "listener.whisper.process_worker",
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                        env=worker_environment(),
                    )
                if generation != self.epoch:
                    raise ValueError(
                        "Speech startup cancelled by mode transition"
                    )
                process: asyncio.subprocess.Process = self.process
                assert process.stdin is not None and process.stdout is not None
                header: bytes = (
                    json.dumps(
                        {"encoded": encoded, "size": len(audio)}
                    ).encode()
                    + b"\n"
                )

                async with asyncio.timeout(
                    float(os.environ.get("SENKO_WHISPER_TIMEOUT", "180"))
                ):
                    process.stdin.write(header)
                    process.stdin.write(audio)
                    await process.stdin.drain()
                    length: int = struct.unpack(
                        "!I", await process.stdout.readexactly(4)
                    )[0]
                    if length > 1024 * 1024:
                        raise ValueError("Speech result exceeds limit")
                    response: dict[str, str] = json.loads(
                        await process.stdout.readexactly(length)
                    )

                if "error" in response:
                    raise ValueError(
                        "Local speech worker failed: " + response["error"]
                    )
                self.ready.set()
                return response["text"]
            except asyncio.IncompleteReadError as error:
                await self._terminate()
                raise ValueError(
                    "Local Whisper worker exited; check installed model, device and dtype"
                ) from error
            except BaseException:
                # Після скасування зупиняємо саме обчислення. Скасування
                # очікування to_thread залишило б його працювати.
                await self._terminate()
                raise

    async def _terminate(self) -> None:
        process: asyncio.subprocess.Process | None = self.process
        self.ready.clear()
        self.process = None

        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()

    async def close(self) -> None:
        # Спершу позначаємо запити в черзі як застарілі, потім
        # перериваємо читання з дочірнього процесу.
        self.closing += 1
        self.epoch += 1
        try:
            await self._terminate()
            async with self.lock:
                await self._terminate()
        finally:
            self.closing -= 1
