# Перевіряємо обробку запитів на знімок екрана.

"""Offline screenshot capture and multimodal tool contracts."""

import asyncio
import base64
import os
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from openai.types.responses import ResponseFunctionToolCall

from core.ipc import CoreIPC
from senko_client.vision import capture_screen
from senko_protocol.dbus import MAX_PAYLOAD_SIZE
from tools import Tool


PNG: bytes = b"\x89PNG\r\n\x1a\nimage"


class VisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_streams_png_without_file(self) -> None:
        for wayland in (True, False):
            stream: asyncio.StreamReader = asyncio.StreamReader()
            stream.feed_data(PNG[:4])
            stream.feed_data(PNG[4:])
            stream.feed_eof()
            process: Any = AsyncMock()
            process.stdout = stream
            process.returncode = 0
            process.wait.return_value = 0
            environment: dict[str, str] = (
                {"WAYLAND_DISPLAY": "wayland-0"} if wayland else {}
            )

            with (
                patch.dict(os.environ, environment, clear=True),
                patch(
                    "asyncio.create_subprocess_exec",
                    return_value=process,
                ) as spawn,
            ):
                self.assertEqual(await capture_screen(), PNG)

            self.assertEqual(
                spawn.call_args.args,
                (
                    ("grim", "-t", "png", "-")
                    if wayland
                    else ("import", "-window", "root", "png:-")
                ),
            )

    async def test_capture_failure_terminates_process(self) -> None:
        process: Any = AsyncMock()
        process.stdout.read.return_value = b"bad image"
        process.returncode = None
        process.wait.return_value = 1
        process.kill = unittest.mock.Mock()
        # Після некоректних байтів потік завершується.
        process.stdout.read.side_effect = [b"bad image", b""]

        with patch("asyncio.create_subprocess_exec", return_value=process):
            with self.assertRaises(RuntimeError):
                await capture_screen()

        process.kill.assert_called_once()

    async def test_capture_cancellation_and_size_limit_stop_process(
        self,
    ) -> None:
        for oversized in (False, True):
            process: Any = AsyncMock()
            process.returncode = None
            process.kill = unittest.mock.Mock()

            if oversized:
                process.stdout.read.return_value = b"x" * (
                    MAX_PAYLOAD_SIZE + 1
                )
            else:
                process.stdout.read.side_effect = asyncio.CancelledError

            with patch("asyncio.create_subprocess_exec", return_value=process):
                with self.assertRaises(
                    ValueError if oversized else asyncio.CancelledError
                ):
                    await capture_screen()

            process.kill.assert_called_once()
            process.wait.assert_awaited_once()

    async def test_core_requests_cancellable_capture_and_rejects_invalid_data(
        self,
    ) -> None:
        ipc: CoreIPC = CoreIPC.__new__(CoreIPC)
        ipc.connection = AsyncMock()
        ipc.connection.desktops.return_value = ["desktop"]
        ipc.connection.call.return_value = [PNG]
        self.assertEqual(await ipc.capture_screen(), PNG)
        self.assertEqual(
            ipc.connection.call.call_args.args[3], "CaptureScreen"
        )
        self.assertTrue(ipc.connection.call.call_args.kwargs["cancellable"])

        for data in (b"invalid", PNG + b"x" * MAX_PAYLOAD_SIZE):
            ipc.connection.call.return_value = [data]
            with self.assertRaises(ValueError):
                await ipc.capture_screen()

    async def test_tool_passes_image_as_multimodal_output(self) -> None:
        from core.components.runtime import Runtime

        runtime: Any = unittest.mock.Mock()
        runtime.ipc.capture_screen = AsyncMock(return_value=PNG)

        with patch("core.components.runtime.Runtime", return_value=runtime):
            result: Any = await Tool.execute(
                ResponseFunctionToolCall(
                    type="function_call",
                    name="vision_screenshot",
                    arguments="{}",
                    call_id="capture",
                    id="call",
                )
            )

        self.assertEqual(result["call_id"], "capture")
        self.assertEqual(
            result["output"],
            [
                {
                    "type": "input_image",
                    "detail": "high",
                    "image_url": "data:image/png;base64,"
                    + base64.b64encode(PNG).decode("ascii"),
                }
            ],
        )
        self.assertIn("vision_screenshot", Tool.tools)
