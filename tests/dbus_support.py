# Спільне тестове оточення запускає окремий демон D-Bus.

"""Real private-daemon fixture shared by integration tests and measurements."""

import asyncio
import os
from pathlib import Path
import tempfile
from typing import TextIO

from deployment.configure_dbus import bus_config


class PrivateDaemon:
    def __init__(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory(prefix="senko-dbus-")
        )
        self.root: Path = Path(self.directory.name)
        self.socket: Path = self.root / "senko.sock"
        self.config: Path = self.root / "bus.conf"
        self.log: TextIO = (self.root / "daemon.log").open("w+")
        self.process: asyncio.subprocess.Process | None = None
        self.config.write_text(
            bus_config(os.getuid(), [os.getuid()], self.socket)
        )

    async def start(self, notify: Path | None = None) -> None:
        environment: dict[str, str] = {
            key: value
            for key, value in os.environ.items()
            if key != "NOTIFY_SOCKET"
        }
        if notify is not None:
            environment["NOTIFY_SOCKET"] = str(notify)
        self.process = await asyncio.create_subprocess_exec(
            "dbus-daemon",
            "--nofork",
            "--nopidfile",
            f"--config-file={self.config}",
            stdout=self.log,
            stderr=self.log,
            env=environment,
        )

        async with asyncio.timeout(5):
            while not self.socket.exists():
                if self.process.returncode is not None:
                    raise RuntimeError((self.root / "daemon.log").read_text())
                await asyncio.sleep(0.005)
        # Після готовності демона відтворюємо крок ExecStartPost служби.
        self.socket.chmod(0o660)

    async def stop(self) -> None:
        if self.process is not None and self.process.returncode is None:
            self.process.terminate()
            await asyncio.wait_for(self.process.wait(), 5)
        self.process = None

    async def close(self) -> None:
        await self.stop()
        self.log.close()
        self.directory.cleanup()
