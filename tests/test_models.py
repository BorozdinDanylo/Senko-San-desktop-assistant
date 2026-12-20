# Перевіряємо повторне використання моделей, відновлення після збою й
# вивантаження.

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from typing import Any

from core.components.mode import ModeState
from core.memory.service import MemoryService
from core.models import LocalModels, SLEEP_SECONDS
from core.speech import SpeechService
from senko_protocol.enum import RuntimeMode


# Процеси й канали справжні. Обчислення моделі замінюємо передбачуваними
# відповідями.
CHILD: str = """
import json, struct, sys, time
source = sys.stdin.buffer
time.sleep(.1)
if sys.argv[1] == "embedding":
    source.readline()
    print('{"ready":"cpu"}', flush=True)
    for line in source:
        print(json.dumps({"matches":[json.loads(line)["query"]],"device":"cpu"}), flush=True)
else:
    for line in source:
        data = source.read(json.loads(line)["size"])
        if data == b"slow":
            time.sleep(.1)
        payload = json.dumps({"text":data.decode()}).encode()
        sys.stdout.buffer.write(struct.pack("!I",len(payload))+payload)
        sys.stdout.buffer.flush()
"""


class ModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_start_reuse_cancel_crash_and_expiry(self) -> None:
        self.assertEqual(SLEEP_SECONDS, 120)
        speech: SpeechService = SpeechService()
        memory: MemoryService = MemoryService()
        memory.model = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(SpeechService, "current", speech))
        self.enterContext(
            patch.multiple(ModeState, mode=RuntimeMode.ACTIVE, generation=1)
        )
        models: LocalModels = LocalModels(memory)
        self.addAsyncCleanup(models.close)
        spawn: Any = asyncio.create_subprocess_exec
        children: list[asyncio.subprocess.Process] = []

        async def fake(
            *args: str, **kwargs: Any
        ) -> asyncio.subprocess.Process:
            name: str = "embedding" if "memory" in args[2] else "speech"
            process: asyncio.subprocess.Process = await spawn(
                sys.executable, "-c", CHILD, name, **kwargs
            )
            children.append(process)
            return process

        self.enterContext(
            patch("asyncio.create_subprocess_exec", side_effect=fake)
        )
        self.enterContext(patch("core.models.SLEEP_SECONDS", 0.15))
        await models.transition(RuntimeMode.ACTIVE)
        short: asyncio.Task[str] = asyncio.create_task(
            speech.transcribe(b"start", encoded=False)
        )

        while len(children) < 2:
            await asyncio.sleep(0.001)
        self.assertFalse(speech.ready.is_set())
        ModeState.mode = RuntimeMode.SLEEP

        await models.transition(RuntimeMode.SLEEP)
        await asyncio.sleep(0.03)
        ModeState.mode = RuntimeMode.SILENT

        await models.transition(RuntimeMode.SILENT)
        self.assertEqual(await short, "start")
        await memory.retrieve("first")
        self.assertIn("first", memory.context)
        await memory.retrieve("second")
        self.assertNotIn("first", memory.context)
        slow: asyncio.Task[str] = asyncio.create_task(
            speech.transcribe(b"slow", encoded=False)
        )

        await asyncio.sleep(0.01)
        slow.cancel()
        await asyncio.gather(slow, return_exceptions=True)
        self.assertEqual(
            await speech.transcribe(b"next", encoded=False), "next"
        )
        self.assertEqual(len(children), 2)
        assert memory.process
        memory.process.kill()
        await memory.process.wait()
        await memory.retrieve("recovered")
        self.assertIn("recovered", memory.context)
        self.assertEqual(len(children), 3)
        ModeState.mode = RuntimeMode.SLEEP

        await models.transition(RuntimeMode.SLEEP)
        ModeState.generation += 2
        await asyncio.sleep(0.18)
        self.assertTrue(speech.ready.is_set())
        await models.transition(RuntimeMode.SLEEP)
        assert models.timer
        await models.timer
        self.assertTrue(
            all(child.returncode is not None for child in children)
        )
        self.assertFalse(memory.ready.is_set() or speech.ready.is_set())

    async def test_short_and_long_recordings_overlap_startup(self) -> None:
        speech: SpeechService = SpeechService()
        memory: MemoryService = MemoryService()
        memory.model = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(SpeechService, "current", speech))
        spawn: Any = asyncio.create_subprocess_exec

        async def fake(
            *args: str, **kwargs: Any
        ) -> asyncio.subprocess.Process:
            name: str = "embedding" if "memory" in args[2] else "speech"
            return await spawn(
                sys.executable,
                "-c",
                CHILD.replace("sleep(.1)", "sleep(10)"),
                name,
                **kwargs,
            )

        self.enterContext(
            patch("asyncio.create_subprocess_exec", side_effect=fake)
        )
        models: LocalModels = LocalModels(memory)
        self.addAsyncCleanup(models.close)
        duration: int

        for duration in (1, 15):
            await models.transition(RuntimeMode.ACTIVE)
            samples: list[str] = []
            for second in range(duration):
                samples.append(str(second))
                await asyncio.sleep(1)

            self.assertEqual(speech.ready.is_set(), duration > 10)
            self.assertEqual(memory.ready.is_set(), duration > 10)
            async with asyncio.timeout(1 if duration > 10 else 12):
                text: str = await speech.transcribe(
                    ",".join(samples).encode(), encoded=False
                )
                await memory.retrieve(text)
                self.assertEqual(text, ",".join(map(str, range(duration))))
                self.assertIn(text, memory.context)

            await models.close()
