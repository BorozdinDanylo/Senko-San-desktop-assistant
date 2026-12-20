# VoiceStudio керує запуском сервера, профілем голосу й потоковою
# обробкою звуку.

"""Offline VoiceStudio process and prepared OmniVoice profile."""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, suppress
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import signal
from socket import SO_PEERCRED, SOL_SOCKET
import struct
from tempfile import TemporaryDirectory
from typing import Any
import wave

import av
import httpx
import numpy as np
from senko_protocol.pcm import BLOCK_BYTES, CHANNELS, RATE

from voice.model.rvc import RvcWorker

logger: logging.Logger = logging.getLogger(__name__)
MODEL: str = "k2-fsa/OmniVoice"
DETAILS: str = "/models/licenses/details/" + MODEL
PITCH_SEMITONES: float = -2.0
TEMPO: float = 0.85
SOURCE_RATE: int = round(RATE * 2 ** (PITCH_SEMITONES / 12))
# Зміна частоти дискретизації знижує тон і сповільнює звук. Компенсуємо
# зміну швидкості під час синтезу.
SYNTHESIS_SPEED: float = TEMPO * RATE / SOURCE_RATE
HASHES: dict[str, str] = {
    "wav": "d66ba6bf619d25030bee3086a606aae78c21c997bc65aa5d9999635ae39526b1",
    "txt": "73e3c3723d71b22c6f0ef9458a44851c39372c7ccb6fb76b96a181ee3c1d1bfa",
}


def playback_offset(pcm: bytes) -> int:
    """Skip near-silent RVC padding, keeping at least 60 ms before the first soft onset."""
    frame: int = RATE // 100
    count: int = min(len(pcm) // (2 * frame), 50)
    if not count:
        return 0
    # Перевіряємо перші 500 мс кадрами по 10 мс. Зберігаємо сталий звук
    # понад −60 дБFS RMS або короткий пік понад −50 дБFS, щоб не зрізати
    # тихі приголосні.
    prefix: np.ndarray = (
        np.frombuffer(pcm, "<i2", count=count * frame)
        .reshape(count, frame)
        .astype(np.int32)
    )
    active: np.ndarray = np.flatnonzero(
        (np.mean(prefix * prefix, axis=1) > 32**2)
        | (np.max(np.abs(prefix), axis=1) > 100)
    )
    return 2 * frame * max(0, int(active[0]) - 6) if active.size else 0


class VoiceStudio:
    def __init__(self) -> None:
        self.root: Path = (
            Path(
                os.getenv(
                    "SENKO_VS_RUNTIME_DIR", "~/senko-lab-tts/voice-runtime"
                )
            )
            .expanduser()
            .resolve()
        )
        self.rvc: RvcWorker | None = (
            RvcWorker(self.root)
            if (self.root / "clean-rvc").is_file()
            else None
        )
        self.process: asyncio.subprocess.Process | None = None
        self.pidfd: int | None = None
        self.server_pid: int | None = None
        self.http: httpx.AsyncClient | None = None
        self.directory: TemporaryDirectory[str] | None = None
        self.ready: bool = False
        self.profile: str = ""
        self.recent: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        self.conversions: set[asyncio.Task[bytes]] = set()
        self.lock: asyncio.Lock = asyncio.Lock()

    def check_root(self) -> None:
        metadata: os.stat_result = self.root.stat()
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise PermissionError("VoiceStudio runtime must be private")

    async def launch(self) -> httpx.AsyncClient:
        if self.process is not None:
            raise RuntimeError("Server already launched")
        root: Path = self.root
        lab: Path = root.parent
        source: Path = lab / "vs-test/vs"
        python: Path = root / "server/bin/python"
        self.check_root()

        for name in ("data", "home", "hf"):
            (root / name).mkdir(mode=0o700, exist_ok=True)
        self.directory = TemporaryDirectory(dir=root)
        socket: Path = Path(self.directory.name) / "api"
        launcher: Path = Path(__file__).with_name("server.py").resolve()
        packages: str = "lib/python3.12/site-packages"
        env: dict[str, str] = {
            "PATH": "/usr/bin",
            "HOME": str(root / "home"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(
                map(
                    str,
                    (
                        source / "backend",
                        source,
                        root / "server" / packages,
                        lab / "env" / packages,
                    ),
                )
            ),
            "TORCHINDUCTOR_CACHE_DIR": str(root / "inductor"),
            "TRITON_CACHE_DIR": str(root / "triton"),
            "OMP_NUM_THREADS": "4",
            "HF_HOME": str(root / "hf"),
            "HF_HUB_CACHE": str(root / "hf/hub"),
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "OMNIVOICE_DATA_DIR": str(root / "data"),
            "OMNIVOICE_MODEL": str(lab / "omni"),
            "OMNIVOICE_MCP_DISABLE": "1",
            "OMNIVOICE_PRELOAD_WATERMARK": "0",
            "OMNIVOICE_PRELOAD_CAPTURE_ASR": "0",
            "OMNIVOICE_PRELOAD_TTS_ASR": "0",
            "OMNIVOICE_ASR_BACKEND": "faster-whisper",
            "ASR_MODEL_FASTER": "Systran/faster-whisper-base",
            "OMNIVOICE_EAGER_INIT": "1",
            "TORCH_COMPILE_DISABLE": "1",
        }
        args: list[str] = [
            "/usr/bin/bwrap",
            "--unshare-net",
            "--die-with-parent",
            "--proc",
            "/proc",
            "--dev-bind",
            "/dev",
            "/dev",
            "--tmpfs",
            "/tmp",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib",
            "/lib64",
        ]

        for path in (
            Path("/usr"),
            Path("/etc"),
            Path("/sys"),
            source,
            lab / "env",
            lab / "omni",
            python.resolve().parents[1],
            launcher,
        ):
            args.extend(["--ro-bind", str(path), str(path)])

        args.extend(
            [
                "--bind",
                str(root),
                str(root),
                "--chdir",
                str(root),
                str(python),
                str(launcher),
                str(socket),
            ]
        )
        self.process = await asyncio.create_subprocess_exec(
            *args,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            umask=0o077,
        )
        self.http = httpx.AsyncClient(
            base_url="http://127.0.0.1:18642",
            trust_env=False,
            follow_redirects=False,
            transport=httpx.AsyncHTTPTransport(uds=str(socket)),
            timeout=30,
        )

        async with asyncio.timeout(90):
            while not socket.exists():
                if self.process.returncode is not None:
                    raise RuntimeError("VoiceStudio exited during startup")
                await asyncio.sleep(0.1)
            # Батьківським процесом залишається bwrap. Перед надсиланням
            # приватних запитів встановлюємо, який процес є сервером.
            writer: asyncio.StreamWriter
            _, writer = await asyncio.open_unix_connection(socket)

            try:
                credentials: bytes = writer.get_extra_info(
                    "socket"
                ).getsockopt(SOL_SOCKET, SO_PEERCRED, 12)
                pid: int
                uid: int
                pid, uid, _ = struct.unpack("iII", credentials)
                self.pidfd = os.pidfd_open(pid)
                children: Path = Path(
                    f"/proc/{self.process.pid}/task/{self.process.pid}/children"
                )

                if (
                    uid != os.getuid()
                    or str(pid) not in children.read_text().split()
                ):
                    os.close(self.pidfd)
                    self.pidfd = None
                    raise PermissionError("Unexpected VoiceStudio process")
                self.server_pid = pid
            finally:
                writer.close()
                await writer.wait_closed()

            (await self.http.get("/health")).raise_for_status()

        return self.http

    async def close(self) -> None:
        async with self.lock:
            self.recent.clear()
            task: asyncio.Task[bytes]
            for task in self.conversions:
                task.cancel()

            if self.conversions:
                await asyncio.gather(*self.conversions, return_exceptions=True)
            if self.rvc:
                await self.rvc.close()
            if self.http:
                await self.http.aclose()
                self.http = None

            if self.process and self.process.returncode is None:
                with suppress(ProcessLookupError):
                    if self.server_pid is not None and self.pidfd is not None:
                        signal.pidfd_send_signal(self.pidfd, signal.SIGTERM)
                    else:
                        self.process.terminate()

                try:
                    await asyncio.wait_for(self.process.wait(), 6)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        self.process.kill()  # --die-with-parent also terminates the sandboxed server.
                    await self.process.wait()
            if self.pidfd is not None:
                os.close(self.pidfd)
                self.pidfd = None
            self.server_pid = None
            self.process = None
            self.ready = False
            self.profile = ""
            if self.directory:
                self.directory.cleanup()
                self.directory = None

    async def verify_profile(
        self, http: httpx.AsyncClient, *, install: bool = False
    ) -> str:
        terms: dict[str, Any] = (
            (await http.get(DETAILS)).raise_for_status().json()["acceptance"]
        )
        if terms["accepted"] is not True:
            raise PermissionError(
                "Review model terms with python -m voice.model.studio"
            )

        record: Path = self.root / "selected.json"
        expected: str = os.getenv("SENKO_VS_PROFILE_ID", "")

        if record.exists():
            saved: dict[str, Any] = json.loads(record.read_text())
            if (
                saved["hashes"] != HASHES
                or expected
                and expected != saved["id"]
            ):
                raise ValueError("Unexpected voice identity")
            expected = saved["id"]

        if not expected and install:
            profiles: list[dict[str, Any]] = (
                (await http.get("/profiles")).raise_for_status().json()
            )
            if any(row["id"] != "demo0001" for row in profiles):
                raise ValueError(
                    "Nonempty profile database. Verify SENKO_VS_PROFILE_ID"
                )
            ref: Path = self.root.parent / "vs-test/prepared-evening"
            pair: dict[str, bytes] = {
                ext: (ref / f"selected.{ext}").read_bytes() for ext in HASHES
            }
            if any(
                hashlib.sha256(pair[key]).hexdigest() != digest
                for key, digest in HASHES.items()
            ):
                raise ValueError("Reference checksum mismatch")
            created: httpx.Response = await http.post(
                "/profiles",
                data={
                    "name": "selected",
                    "kind": "clone",
                    "ref_text": pair["txt"].decode(),
                },
                files={
                    "ref_audio": ("selected.wav", pair["wav"], "audio/wav")
                },
                timeout=120,
            )
            expected = created.raise_for_status().json()["id"]

        if not expected or not expected.isalnum():
            raise ValueError(
                "Run python -m voice.model.studio to register selected"
            )
        profile: dict[str, Any] = (
            (await http.get(f"/profiles/{expected}")).raise_for_status().json()
        )
        wav: Path = self.root / "data/voices" / f"{expected}.wav"

        if (
            profile["id"] != expected
            or profile["kind"] != "clone"
            or profile["name"] != "selected"
            or profile["ref_audio_path"] != wav.name
            or profile.get("locked_audio_path")
            or hashlib.sha256(profile["ref_text"].encode()).hexdigest()
            != HASHES["txt"]
            or hashlib.sha256(wav.read_bytes()).hexdigest() != HASHES["wav"]
        ):
            raise ValueError("Voice profile mismatch")

        if install and not record.exists():
            with record.open("x") as output:
                json.dump({"id": expected, "hashes": HASHES}, output)
            record.chmod(0o600)
        return expected

    async def warm(self) -> None:
        async with self.lock:
            if self.ready:
                return
            if self.rvc:
                self.check_root()
                await self.rvc.prepare()
            http: httpx.AsyncClient = await self.launch()
            self.profile = await self.verify_profile(http)

            async for _ in self.stream(
                "Доброго ранку! Як ти спав?", cold=True
            ):
                pass
            assert self.directory is not None
            if not (Path(self.directory.name) / "api.cuda").exists():
                raise RuntimeError("CUDA FP16 not confirmed")
            self.ready = True
            logger.info(
                "VoiceStudio ready pid=%s (CUDA FP16, %s)",
                self.server_pid,
                "32 steps + B2 RVC" if self.rvc else "16 steps",
            )

    async def wav(self, text: str) -> bytes:
        """Buffered adapter for consumers using the original AudioOutput interface."""
        output: BytesIO = BytesIO()
        with wave.open(output, "wb") as writer:
            writer.setparams((CHANNELS, 2, RATE, 0, "NONE", ""))
            block: bytes
            async for block in self.stream(text, buffered=True):
                writer.writeframesraw(block)

        return output.getvalue()

    def conversion_done(self, task: asyncio.Task[bytes]) -> None:
        self.conversions.discard(task)
        if not task.cancelled():
            task.exception()

    async def convert(self, pcm: bytes) -> bytes:
        assert self.rvc
        if not self.ready:
            return await self.rvc.convert(pcm)
        # Дочитати перерваний кадр швидше, ніж заново завантажити ваги.
        # Блокування конвертера змусить наступний запит зачекати.
        task: asyncio.Task[bytes] = asyncio.create_task(self.rvc.convert(pcm))
        self.conversions.add(task)
        task.add_done_callback(self.conversion_done)

        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Покинутий результат не відтворюємо й не кешуємо. Якщо кадр
            # зависне, обробник закриє канал упродовж двох секунд.
            timeout: asyncio.TimerHandle = (
                asyncio.get_running_loop().call_later(2, task.cancel)
            )
            task.add_done_callback(lambda _: timeout.cancel())
            raise

    async def stream(
        self, text: str, *, cold: bool = False, buffered: bool = False
    ) -> AsyncIterator[bytes]:
        if self.rvc:
            # Повторно використовуємо лише повні фрази RVC із заданим
            # зерном генератора. Для активного профілю тримаємо в
            # пам’яті до 2 МіБ.
            key: tuple[str, str] = (self.profile, text)
            converted: bytes | None = (
                self.recent.get(key) if self.ready and not cold else None
            )
            if converted is None:
                audio: bytearray = bytearray()
                async with aclosing(
                    self._pcm(text, cold=cold, buffered=True)
                ) as raw:
                    async for chunk in raw:
                        audio.extend(chunk)

                converted = await self.convert(bytes(audio))
                if (
                    self.ready
                    and not cold
                    and len(text) <= 100
                    and len(converted) <= 256 * 1024
                ):
                    self.recent[key] = converted
                    if len(self.recent) > 8:
                        self.recent.popitem(last=False)
            else:
                self.recent.move_to_end(key)
            offset: int = 0 if buffered or cold else playback_offset(converted)

            for start in range(offset, len(converted), BLOCK_BYTES):
                yield converted[start : start + BLOCK_BYTES]
            return

        # Зберігаємо стан фільтра між частинами HTTP-відповіді та
        # скидаємо його на межі реплік.
        resampler: av.AudioResampler = av.AudioResampler(
            format="s16", layout="mono", rate=RATE
        )

        def convert(frame: av.AudioFrame | None) -> Iterator[bytes]:
            output: av.AudioFrame
            for output in resampler.resample(frame):
                pcm: bytes = output.to_ndarray().tobytes()
                for offset in range(0, len(pcm), BLOCK_BYTES):
                    yield pcm[offset : offset + BLOCK_BYTES]

        async with aclosing(
            self._pcm(text, cold=cold, buffered=buffered)
        ) as source:
            block: bytes
            async for block in source:
                frame: av.AudioFrame = av.AudioFrame(
                    format="s16", layout="mono", samples=len(block) // 2
                )
                frame.sample_rate = SOURCE_RATE
                frame.planes[0].update(block)

                for data in convert(frame):
                    yield data

        for data in convert(None):
            yield data

    async def _pcm(
        self, text: str, *, cold: bool = False, buffered: bool = False
    ) -> AsyncIterator[bytes]:
        if not self.http or not self.profile:
            raise RuntimeError("VoiceStudio unavailable")
        body: dict[str, str | int | float] = {
            "model": "omnivoice",
            "voice": self.profile,
            "input": text,
            "language": "uk",
            "response_format": "pcm",
            "num_step": 16,
            "speed": SYNTHESIS_SPEED,
        }
        if self.rvc:
            body.update(num_step=32, speed=1.0, seed=106)
        if not buffered:
            body["stream_format"] = "audio"
        tail: bytes = b""
        received: bool = False

        async with self.http.stream(
            "POST", "/v1/audio/speech", json=body, timeout=120 if cold else 30
        ) as reply:
            reply.raise_for_status()
            if (
                reply.headers.get("content-type", "").split(";")[0]
                != "audio/pcm"
            ):
                raise ValueError("Expected audio/pcm")
            block: bytes

            async for block in reply.aiter_bytes():
                data: bytes = tail + block
                stop: int = len(data) & ~1
                tail = data[stop:]

                for offset in range(0, stop, BLOCK_BYTES):
                    received = True
                    yield data[offset : min(offset + BLOCK_BYTES, stop)]

            if tail or not received:
                raise ValueError("Invalid PCM length")


async def setup() -> None:
    studio: VoiceStudio = VoiceStudio()
    try:
        http: httpx.AsyncClient = await studio.launch()
        details: dict[str, Any] = (
            (await http.get(DETAILS)).raise_for_status().json()
        )
        terms: dict[str, Any] = details["acceptance"]

        if not terms["accepted"]:
            print(json.dumps(details["info"], indent=2, ensure_ascii=False))
            if (
                input(
                    "Type ACCEPT to confirm you hold the required rights and accept these terms: "
                )
                != "ACCEPT"
            ):
                return
            (
                await http.post(
                    "/models/licenses/accept",
                    json={
                        "repo_id": MODEL,
                        "fingerprint": terms["fingerprint"],
                        "accepted": True,
                    },
                )
            ).raise_for_status()
        await studio.verify_profile(http, install=True)
        print("Verified selected profile")
    finally:
        await studio.close()


if __name__ == "__main__":
    asyncio.run(setup())
