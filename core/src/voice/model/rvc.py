# Керуємо окремим процесом перетворення голосу RVC.

"""One isolated GPU converter per active VoiceStudio session."""

import asyncio
from contextlib import suppress
from pathlib import Path
import struct
import os


class RvcWorker:
    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self.process: asyncio.subprocess.Process | None = None
        self.lock: asyncio.Lock = asyncio.Lock()

    async def start(self) -> asyncio.subprocess.Process:
        lab: Path = self.root.parent
        source: Path = lab / "rvc-five"
        python: Path = (self.root / "server/bin/python").resolve()
        script: Path = Path(__file__).with_name("rvc_worker.py").resolve()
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
        path: Path

        for path in (
            Path("/usr"),
            Path("/etc"),
            Path("/sys"),
            lab / "env",
            python.resolve().parents[1],
            script,
            script.with_name("rvc_filters.py"),
            source / "deps",
            source / "applio",
            source / "2.zip",
            source / "config.json",
            source / "rmvpe.pt",
            source / "pytorch_model.bin",
        ):
            args.extend(["--ro-bind", str(path), str(path)])

        args.extend(["--chdir", str(source), str(python), str(script)])
        env: dict[str, str] = {
            "PATH": "/usr/bin",
            "HOME": "/tmp",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(
                map(
                    str,
                    (
                        source / "deps",
                        source / "applio",
                        lab / "env/lib/python3.12/site-packages",
                    ),
                )
            ),
            "HF_HUB_OFFLINE": "1",
            "HF_HOME": "/tmp/hf",
            "NUMBA_CACHE_DIR": "/tmp/numba",
            "OMP_NUM_THREADS": "4",
            "OPENBLAS_NUM_THREADS": "1",
            "TORCH_FORCE_WEIGHTS_ONLY_LOAD": "1",
        }
        return await asyncio.create_subprocess_exec(
            *args,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            umask=0o077,
        )

    async def prepare(self) -> None:
        """Start loading the converter while the independent synthesizer starts."""
        async with self.lock:
            if self.process is None:
                self.process = await self.start()

    async def close(self) -> None:
        process: asyncio.subprocess.Process | None = self.process
        self.process = None
        if process is not None:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await process.communicate()

    async def convert(self, pcm: bytes) -> bytes:
        async with self.lock:
            try:
                async with asyncio.timeout(120):
                    if self.process is None:
                        self.process = await self.start()
                    writer: asyncio.StreamWriter | None = self.process.stdin
                    reader: asyncio.StreamReader | None = self.process.stdout
                    assert writer and reader
                    writer.write(struct.pack("<I", len(pcm)) + pcm)
                    await writer.drain()
                    size: int = struct.unpack(
                        "<I", await reader.readexactly(4)
                    )[0]
                    if not size or size % 2 or size > len(pcm) + 4800:
                        raise ValueError("Invalid RVC frame")
                    return await reader.readexactly(size)
            except Exception, asyncio.CancelledError:
                # Відкидаємо неповні кадри, щоб уривки перерваної
                # репліки не потрапили до наступної.
                await self.close()
                raise
