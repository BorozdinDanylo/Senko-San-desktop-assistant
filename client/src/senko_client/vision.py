# Знімок екрана створюється в графічному сеансі користувача.

"""Capture the desktop as PNG bytes without creating image files."""

import asyncio
import os

from senko_protocol.dbus import MAX_PAYLOAD_SIZE


async def capture_screen() -> bytes:
    command: list[str] = (
        ["grim", "-t", "png", "-"]
        if os.environ.get("WAYLAND_DISPLAY")
        else ["import", "-window", "root", "png:-"]
    )
    process: asyncio.subprocess.Process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    try:
        assert process.stdout is not None
        data: bytearray = bytearray()
        chunk: bytes

        while chunk := await process.stdout.read(64 * 1024):
            data.extend(chunk)
            if len(data) > MAX_PAYLOAD_SIZE:
                raise ValueError(
                    "Screenshot exceeds the 16 MiB application limit"
                )

        status: int = await process.wait()
        if status != 0 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError(
                "Screen capture failed; check desktop capture permissions and backend support"
            )
        return bytes(data)
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()
