"""Speech child lifecycle, serialization and cancellation without CUDA or models."""
import asyncio
import json
from pathlib import Path
import struct
import sys
import unittest
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from core.speech import SpeechService


def child() -> Any:
    process: Any = Mock()
    process.returncode = None
    process.stdin = Mock(drain=AsyncMock())
    payload: bytes = json.dumps({"text": "recognized"}).encode()
    process.stdout = Mock(readexactly=AsyncMock(side_effect=[struct.pack("!I", len(payload)), payload]))
    process.wait = AsyncMock()
    return process


class SpeechServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_microphone_and_encoded_voice_reuse_one_child(self) -> None:
        service: SpeechService = SpeechService()
        process: Any = child()
        payload: bytes = json.dumps({"text": "recognized"}).encode()
        process.stdout.readexactly.side_effect = [struct.pack("!I", len(payload)), payload] * 2
        with patch("asyncio.create_subprocess_exec", return_value=process) as spawn:
            self.assertEqual(await service.transcribe(b"samples", encoded=False), "recognized")
            self.assertEqual(await service.transcribe(b"OggS", encoded=True), "recognized")
        spawn.assert_awaited_once()
        self.assertIn(b'"encoded": false', process.stdin.write.call_args_list[0].args[0])
        self.assertIn(b'"encoded": true', process.stdin.write.call_args_list[2].args[0])
        await service.close()
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()

    async def test_cancel_recognition_kills_and_reaps_native_work(self) -> None:
        service: SpeechService = SpeechService()
        process: Any = child()
        started: asyncio.Event = asyncio.Event()
        async def stalled(size: int) -> bytes:
            started.set()
            await asyncio.Event().wait()
            return b""
        process.stdout.readexactly.side_effect = stalled
        with patch("asyncio.create_subprocess_exec", return_value=process):
            task: asyncio.Task[str] = asyncio.create_task(service.transcribe(b"audio", encoded=True))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNone(service.process)
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()

    async def test_close_cancels_pending_generation_during_process_start(self) -> None:
        service: SpeechService = SpeechService()
        process: Any = child()
        started: asyncio.Event = asyncio.Event()
        finish: asyncio.Event = asyncio.Event()
        async def spawn(*args: object, **kwargs: object) -> Any:
            started.set()
            await finish.wait()
            return process
        with patch("asyncio.create_subprocess_exec", side_effect=spawn):
            task: asyncio.Task[str] = asyncio.create_task(service.transcribe(b"audio", encoded=True))
            await started.wait()
            closing: asyncio.Task[None] = asyncio.create_task(service.close())
            await asyncio.sleep(0)
            finish.set()
            with self.assertRaisesRegex(ValueError, "startup cancelled"):
                await task
            await closing
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()
        process.stdin.write.assert_not_called()

    async def test_queued_requests_serialize_and_sleep_invalidates_waiters(self) -> None:
        service: SpeechService = SpeechService()
        process: Any = child()
        first: asyncio.Event = asyncio.Event()
        release: asyncio.Event = asyncio.Event()
        async def stalled(size: int) -> bytes:
            first.set()
            await release.wait()
            raise asyncio.IncompleteReadError(b"", size)
        process.stdout.readexactly.side_effect = stalled
        with patch("asyncio.create_subprocess_exec", return_value=process) as spawn:
            initial: asyncio.Task[str] = asyncio.create_task(service.transcribe(b"first", encoded=True))
            await first.wait()
            queued: asyncio.Task[str] = asyncio.create_task(service.transcribe(b"second", encoded=False))
            await asyncio.sleep(0)
            closing: asyncio.Task[None] = asyncio.create_task(service.close())
            await asyncio.sleep(0)
            release.set()
            results: list[Any] = await asyncio.gather(initial, queued, return_exceptions=True)
            await closing
        self.assertIsInstance(results[0], asyncio.IncompleteReadError)
        self.assertIsInstance(results[1], ValueError)
        spawn.assert_awaited_once()

    async def test_new_request_cannot_spawn_while_close_reaps_child(self) -> None:
        service: SpeechService = SpeechService()
        process: Any = child()
        service.process = process
        reaping: asyncio.Event = asyncio.Event()
        finish: asyncio.Event = asyncio.Event()
        async def wait() -> None:
            reaping.set()
            await finish.wait()
        process.wait.side_effect = wait
        closing: asyncio.Task[None] = asyncio.create_task(service.close())
        await reaping.wait()
        with patch("asyncio.create_subprocess_exec") as spawn:
            with self.assertRaisesRegex(ValueError, "releasing"):
                await service.transcribe(b"new", encoded=True)
        finish.set()
        await closing
        spawn.assert_not_called()
        self.assertIsNone(service.process)

    async def test_real_child_is_reaped_without_loading_native_libraries(self) -> None:
        service: SpeechService = SpeechService()
        process: asyncio.subprocess.Process = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)")
        service.process = process
        await service.close()
        self.assertIsNotNone(process.returncode)
        self.assertIsNone(service.process)

    async def test_size_validation_never_starts_model(self) -> None:
        with patch("asyncio.create_subprocess_exec") as spawn:
            with self.assertRaises(ValueError):
                await SpeechService().transcribe(b"", encoded=True)
        spawn.assert_not_called()
