# Перевіряємо запуск VoiceStudio й обробку потоку синтезованого
# мовлення.

"""Offline speech transport and cancellation tests."""

import asyncio
from collections.abc import AsyncIterator
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
import wave
from unittest.mock import AsyncMock, Mock, patch

import httpx
import numpy as np
import sounddevice as sd

from audio.output import Player
from core.components import Queues
from senko import NewMessage
from senko_client.components import Queues as DesktopQueues
from senko_protocol.pcm import Packet
from voice.model.senko import SenkoVoice
from voice.model.studio import SYNTHESIS_SPEED, VoiceStudio, playback_offset
from voice.model.rvc import RvcWorker


class Body(httpx.AsyncByteStream):
    def __init__(self, blocks: list[bytes]) -> None:
        self.blocks: list[bytes] = blocks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        block: bytes
        for block in self.blocks:
            yield block


class StudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        root: TemporaryDirectory[str] = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.enterContext(
            patch.dict(os.environ, {"SENKO_VS_RUNTIME_DIR": root.name})
        )

    async def test_warm_starts_one_converter_before_verified_synthesis(
        self,
    ) -> None:
        Path(os.environ["SENKO_VS_RUNTIME_DIR"], "clean-rvc").touch()
        studio: VoiceStudio = VoiceStudio()
        assert studio.rvc
        self.addAsyncCleanup(studio.close)
        process: Any = AsyncMock(returncode=0)
        spawn: AsyncMock = self.enterContext(
            patch.object(studio.rvc, "start", return_value=process)
        )
        order: list[str] = []

        async def launch() -> httpx.AsyncClient:
            spawn.assert_awaited_once()
            order.append("launched")
            studio.directory = TemporaryDirectory()
            Path(studio.directory.name, "api.cuda").touch()
            studio.http = httpx.AsyncClient(
                transport=httpx.MockTransport(Mock())
            )
            return studio.http

        async def verify(http: httpx.AsyncClient) -> str:
            order.append("verified")
            return "profile"

        async def pcm(*args: Any, **kwargs: Any) -> AsyncIterator[bytes]:
            order.append("synthesized")
            yield b"input"

        with (
            patch.object(studio, "launch", launch),
            patch.object(studio, "verify_profile", verify),
            patch.object(studio, "_pcm", pcm),
            patch.object(studio.rvc, "convert", return_value=b"1234"),
        ):
            await asyncio.gather(studio.warm(), studio.warm())

        self.assertEqual(order, ["launched", "verified", "synthesized"])
        self.assertTrue(studio.ready)

    async def test_interrupted_stream_drains_only_its_own_frame_and_never_caches_it(
        self,
    ) -> None:
        Path(os.environ["SENKO_VS_RUNTIME_DIR"], "clean-rvc").touch()
        studio: VoiceStudio = VoiceStudio()
        assert studio.rvc
        self.addAsyncCleanup(studio.close)
        studio.ready = True
        started: asyncio.Event = asyncio.Event()
        release: asyncio.Event = asyncio.Event()
        lock: asyncio.Lock = asyncio.Lock()

        async def pcm(text: str, **kwargs: Any) -> AsyncIterator[bytes]:
            yield text.encode()

        async def convert(raw: bytes) -> bytes:
            async with lock:
                if raw == b"old":
                    started.set()
                    await release.wait()
                    return b"1234"
                return b"5678"

        with (
            patch.object(studio, "_pcm", pcm),
            patch.object(studio.rvc, "convert", convert),
        ):
            stale: asyncio.Task[bytes] = asyncio.create_task(studio.wav("old"))
            await asyncio.wait_for(started.wait(), 1)
            stale.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await stale
            self.assertTrue(lock.locked())
            current: asyncio.Task[bytes] = asyncio.create_task(
                studio.wav("current")
            )

            await asyncio.sleep(0)
            release.set()
            with wave.open(BytesIO(await current)) as reader:
                self.assertEqual(reader.readframes(2), b"5678")

            self.assertEqual(list(studio.recent), [("", "current")])
            self.assertFalse(studio.conversions)

    async def test_shutdown_cancels_stalled_drain_before_closing_converter(
        self,
    ) -> None:
        Path(os.environ["SENKO_VS_RUNTIME_DIR"], "clean-rvc").touch()
        studio: VoiceStudio = VoiceStudio()
        assert studio.rvc
        studio.ready = True
        started: asyncio.Event = asyncio.Event()

        async def stall(raw: bytes) -> bytes:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("Unexpected frame")

        with patch.object(studio.rvc, "convert", stall):
            abandoned: asyncio.Task[bytes] = asyncio.create_task(
                studio.convert(b"x")
            )
            await asyncio.wait_for(started.wait(), 1)
            abandoned.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await abandoned
            await asyncio.wait_for(studio.close(), 0.5)

        self.assertFalse(studio.conversions)
        self.assertFalse(studio.ready)

    async def test_stalled_frame_gets_cancelled_after_the_drain_grace_period(
        self,
    ) -> None:
        Path(os.environ["SENKO_VS_RUNTIME_DIR"], "clean-rvc").touch()
        studio: VoiceStudio = VoiceStudio()
        self.addAsyncCleanup(studio.close)
        assert studio.rvc
        studio.ready = True
        started: asyncio.Event = asyncio.Event()
        stopped: asyncio.Event = asyncio.Event()

        async def stall(raw: bytes) -> bytes:
            started.set()
            try:
                await asyncio.Event().wait()
                raise AssertionError("Unexpected frame")
            finally:
                stopped.set()

        with patch.object(studio.rvc, "convert", stall):
            abandoned: asyncio.Task[bytes] = asyncio.create_task(
                studio.convert(b"x")
            )
            await asyncio.wait_for(started.wait(), 1)
            abandoned.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await abandoned
            self.assertFalse(stopped.is_set())
            await asyncio.wait_for(stopped.wait(), 3)
            # Обробник спершу встановлює stopped у finally, а вже потім
            # запускаються обробники завершення.
            await asyncio.sleep(0)
            self.assertFalse(studio.conversions)

    def test_padding_detection_ignores_low_noise_but_preserves_transients(
        self,
    ) -> None:
        samples: np.ndarray = np.zeros(24000, dtype="<i2")
        samples[200] = 45
        samples[240 * 30] = -32768
        self.assertEqual(playback_offset(samples.tobytes()), 2 * 240 * 24)
        samples[240] = 101
        self.assertEqual(playback_offset(samples.tobytes()), 0)
        samples[:12000] = 0
        samples[12500] = 200
        self.assertEqual(playback_offset(samples.tobytes()), 0)

    async def test_only_streamed_rvc_skips_quiet_lead_in_and_preserves_soft_onsets(
        self,
    ) -> None:
        Path(os.environ["SENKO_VS_RUNTIME_DIR"], "clean-rvc").touch()
        studio: VoiceStudio = VoiceStudio()
        studio.ready = True
        studio.profile = "test"
        leading: bytes = np.full(4800, -2, dtype="<i2").tobytes()
        breath: bytes = np.full(2400, -35, dtype="<i2").tobytes()
        tone: bytes = np.full(2400, 1000, dtype="<i2").tobytes()
        converted: bytes = leading + breath + tone + leading + tone
        studio.recent["test", "Фраза"] = converted
        audio: bytes = b"".join(
            [block async for block in studio.stream("Фраза")]
        )
        self.assertEqual(
            audio, leading[-2880:] + breath + tone + leading + tone
        )

        with wave.open(BytesIO(await studio.wav("Фраза"))) as reader:
            self.assertEqual(reader.readframes(reader.getnframes()), converted)
        self.assertEqual(playback_offset(leading * 3), 0)
        self.assertEqual(playback_offset(tone), 0)
        self.assertEqual(playback_offset(leading[:200] + breath), 0)
        self.assertEqual(playback_offset(b""), 0)
        await studio.close()

    async def test_clean_voice_converts_whole_phrase_before_packetizing(
        self,
    ) -> None:
        Path(os.environ["SENKO_VS_RUNTIME_DIR"], "clean-rvc").touch()
        studio: VoiceStudio = VoiceStudio()
        self.assertIsInstance(studio.rvc, RvcWorker)
        studio.profile = "id"
        converted: bytes = b"ab" * 5100

        def reply(request: httpx.Request) -> httpx.Response:
            body: dict[str, Any] = json.loads(request.content)
            self.assertNotIn("stream_format", body)
            self.assertEqual(
                (body["speed"], body["num_step"], body["seed"]), (1.0, 32, 106)
            )
            return httpx.Response(
                200,
                headers={"content-type": "audio/pcm"},
                stream=Body([b"a", b"bcd"]),
            )

        async with httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(reply)
        ) as client:
            studio.http = client
            with patch.object(
                RvcWorker, "convert", AsyncMock(return_value=converted)
            ) as convert:
                blocks: list[bytes] = [
                    part async for part in studio.stream("Тест")
                ]
                self.assertEqual(list(map(len, blocks)), [9600, 600])
                self.assertEqual(b"".join(blocks), converted)
                convert.assert_awaited_once_with(b"abcd")

                with wave.open(BytesIO(await studio.wav("Тест"))) as reader:
                    self.assertEqual(reader.readframes(5100), converted)

    async def test_only_complete_seeded_phrases_are_reused_within_one_session(
        self,
    ) -> None:
        Path(os.environ["SENKO_VS_RUNTIME_DIR"], "clean-rvc").touch()
        studio: VoiceStudio = VoiceStudio()
        studio.ready = True
        studio.profile = "profile"

        async def pcm(*args: Any, **kwargs: Any) -> AsyncIterator[bytes]:
            yield b"abcd"

        with (
            patch.object(studio, "_pcm", pcm),
            patch.object(
                RvcWorker,
                "convert",
                AsyncMock(return_value=b"1234"),
            ) as convert,
        ):
            first: bytes = await studio.wav("Привіт!")
            self.assertEqual(await studio.wav("Привіт!"), first)
            convert.assert_awaited_once()
            studio.profile = "different"

            await studio.wav("Привіт!")
            self.assertEqual(convert.await_count, 2)
            index: int

            for index in range(10):
                await studio.wav(str(index))
            self.assertEqual(len(studio.recent), 8)
            await studio.close()
            self.assertFalse(studio.recent)

    async def test_cancel_discards_rvc_pipe(self) -> None:
        worker: RvcWorker = RvcWorker(Path("."))
        process: Any = AsyncMock()
        process.returncode = None
        process.stdin.write = Mock()
        entered: asyncio.Event = asyncio.Event()

        async def stall(size: int) -> bytes:
            entered.set()
            await asyncio.Event().wait()
            return b""

        process.stdout.readexactly = stall
        worker.process = process

        with patch.object(process, "kill", new_callable=Mock) as kill:
            task: asyncio.Task[bytes] = asyncio.create_task(
                worker.convert(b"ab")
            )
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertIsNone(worker.process)
            kill.assert_called_once()
            process.communicate.assert_awaited_once()

    async def synthesize(
        self, blocks: list[bytes], status: int = 200, mime: str = "audio/pcm"
    ) -> bytes:
        def reply(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/audio/speech")
            self.assertEqual(
                json.loads(request.content),
                {
                    "input": "Привіт",
                    "voice": "id",
                    "language": "uk",
                    "model": "omnivoice",
                    "stream_format": "audio",
                    "response_format": "pcm",
                    "num_step": 16,
                    "speed": SYNTHESIS_SPEED,
                },
            )
            return httpx.Response(
                status, headers={"content-type": mime}, stream=Body(blocks)
            )

        studio: VoiceStudio = VoiceStudio()
        studio.profile = "id"

        async with httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(reply)
        ) as client:
            studio.http = client
            parts: list[bytes] = [part async for part in studio._pcm("Привіт")]
            self.assertTrue(
                all(
                    0 < len(part) <= 9600 and not len(part) % 2
                    for part in parts
                )
            )
            return b"".join(parts)

    async def test_buffered_wav(self) -> None:
        tone: bytes = (
            (12000 * np.sin(2 * np.pi * 440 * np.arange(24000) / 24000))
            .astype("<i2")
            .tobytes()
        )

        formats: list[str | None] = []

        def reply(request: httpx.Request) -> httpx.Response:
            formats.append(json.loads(request.content).get("stream_format"))
            self.assertAlmostEqual(
                json.loads(request.content)["speed"], 0.95407, places=5
            )
            return httpx.Response(
                200,
                headers={"content-type": "audio/pcm"},
                stream=Body([tone[:501], tone[501:]]),
            )

        studio: VoiceStudio = VoiceStudio()
        studio.profile = "id"

        async with httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(reply)
        ) as client:
            studio.http = client
            with wave.open(BytesIO(await studio.wav("Test"))) as audio:
                self.assertEqual(audio.getparams()[:3], (1, 2, 24000))
                samples: np.ndarray = np.frombuffer(
                    audio.readframes(audio.getnframes()), dtype="<i2"
                )
                self.assertAlmostEqual(
                    SYNTHESIS_SPEED * 24000 / len(samples), 0.85, places=4
                )
                peak: int = int(np.argmax(np.abs(np.fft.rfft(samples))))
                self.assertAlmostEqual(
                    peak * 24000 / len(samples), 440 * 2 ** (-2 / 12), delta=1
                )

            blocks: list[bytes] = [
                block async for block in studio.stream("Test")
            ]
            self.assertTrue(
                all(
                    0 < len(block) <= 9600 and not len(block) % 2
                    for block in blocks
                )
            )
            self.assertEqual(b"".join(blocks), samples.tobytes())
            self.assertEqual(formats, [None, "audio"])

    async def test_pcm_framing_and_errors(self) -> None:
        self.assertEqual(
            await self.synthesize([b"a", b"bc", b"d" * 9999]),
            b"abc" + b"d" * 9999,
        )
        status: int
        for status in (302, 403, 409, 500):
            with self.assertRaises(httpx.HTTPStatusError):
                await self.synthesize([], status)

        with self.assertRaises(ValueError):
            await self.synthesize([b"abc"])
        with self.assertRaises(ValueError):
            await self.synthesize([])

        with self.assertRaises(ValueError):
            await self.synthesize([b"{}"], mime="application/json")

    async def test_concurrent_warm_uses_one_server_and_one_discarded_request(
        self,
    ) -> None:
        studio: VoiceStudio = VoiceStudio()
        calls: list[str] = []

        def reply(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(
                200, headers={"content-type": "audio/pcm"}, content=b"12" * 100
            )

        async with httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(reply)
        ) as client:
            studio.http = client
            studio.directory = TemporaryDirectory()
            Path(studio.directory.name, "api.cuda").touch()

            with (
                patch.object(
                    studio, "launch", AsyncMock(return_value=client)
                ) as launch,
                patch.object(
                    studio,
                    "verify_profile",
                    AsyncMock(return_value="id"),
                ),
            ):
                await asyncio.gather(studio.warm(), studio.warm())
                launch.assert_awaited_once()
                self.assertEqual(calls, ["/v1/audio/speech"])
                self.assertTrue(studio.ready)
                await studio.close()
                self.assertFalse(studio.ready)

    async def test_unaccepted_model_stops_before_profile_or_speech(
        self,
    ) -> None:
        def reply(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "GET")
            self.assertTrue(
                request.url.path.startswith("/models/licenses/details/")
            )
            return httpx.Response(
                200, json={"acceptance": {"accepted": False}}
            )

        async with httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(reply)
        ) as client:
            with self.assertRaises(PermissionError):
                await VoiceStudio().verify_profile(client, install=True)

    async def test_cancel_during_startup_releases_resources(self) -> None:
        studio: VoiceStudio = VoiceStudio()
        started: asyncio.Event = asyncio.Event()

        async def launch() -> httpx.AsyncClient:
            studio.http = httpx.AsyncClient()
            started.set()
            await asyncio.Event().wait()
            return studio.http

        with (
            patch.object(studio, "launch", launch),
            patch.dict(os.environ, {"SENKO_TTS_PROVIDER": "voicestudio"}),
        ):
            voice: SenkoVoice = SenkoVoice()
            voice.studio = studio
            task: asyncio.Task[None] = asyncio.create_task(voice.tts_worker())

            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertIsNone(studio.http)
            await voice.close()

    async def test_no_fish_keys_interrupt_stream_and_reuse_worker(
        self,
    ) -> None:
        packets: list[Packet] = []
        first: asyncio.Event = asyncio.Event()
        closed: asyncio.Event = asyncio.Event()

        async def deliver(packet: Packet) -> None:
            packets.append(packet)
            if packet.action == "chunk":
                first.set()

        async def stream(text: str) -> AsyncIterator[bytes]:
            try:
                yield b"12"
                if text == "old":
                    await asyncio.Event().wait()
            finally:
                closed.set()

        with patch.dict(
            os.environ, {"SENKO_TTS_PROVIDER": "voicestudio"}, clear=True
        ):
            voice: SenkoVoice = SenkoVoice(deliver)

        assert voice.studio
        with (
            patch.object(Queues, "tts_queue", asyncio.Queue()),
            patch.object(
                voice.studio,
                "warm",
                AsyncMock(),
            ),
            patch.object(voice.studio, "stream", stream),
        ):
            task: asyncio.Task[None] = asyncio.create_task(voice.tts_worker())
            try:
                await Queues.tts_queue.put(("a", "old"))
                await Queues.tts_queue.put(("a", "queued"))
                await asyncio.wait_for(first.wait(), 1)
                await voice.stop_talking()
                await voice.stop_talking()
                await asyncio.wait_for(Queues.tts_queue.join(), 1)
                self.assertTrue(closed.is_set())
                await Queues.tts_queue.put(("b", "new"))
                await asyncio.wait_for(Queues.tts_queue.join(), 1)
                self.assertEqual(
                    [p.action for p in packets],
                    ["start", "chunk", "cancel", "start", "chunk", "end"],
                )
                self.assertEqual(packets[-1].generation, NewMessage.generation)
                self.assertFalse(task.done())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await voice.close()

    async def test_play_before_end_and_reject_late_packets(self) -> None:
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        output: Any = np.zeros((3, 1), dtype=np.float32)

        with (
            patch.object(DesktopQueues, "audio_queue", asyncio.Queue()),
            patch("audio.output.sd.stop"),
        ):
            await player.receive_pcm(Packet("a", "s", 4, 0, "start"))
            with self.assertRaises(ValueError):
                await player.receive_pcm(
                    Packet("a", "s", 3, 1, "chunk", b"ab")
                )

            with self.assertRaises(ValueError):
                await player.receive_pcm(
                    Packet("a", "s", 4, 2, "chunk", b"ab")
                )
            await player.receive_pcm(
                Packet("a", "s", 4, 1, "chunk", b"\x00\x40")
            )
            assert player.pcm
            player.pcm.render(output, 3, None, 100)
            self.assertEqual(output[:, 0].tolist(), [0.5, 0, 0])
            await player.receive_pcm(
                Packet("a", "s", 4, 2, "chunk", b"\x00\xc0")
            )
            await player.receive_pcm(Packet("a", "s", 4, 3, "end"))

            with self.assertRaises(sd.CallbackStop):
                player.pcm.render(output, 3, None, 100)
            self.assertEqual(output[:, 0].tolist(), [-0.5, 0, 0])
            await player.interrupt()

            with self.assertRaises(ValueError):
                await player.receive_pcm(
                    Packet("a", "s", 4, 4, "chunk", b"ab")
                )
            await asyncio.wait_for(DesktopQueues.audio_queue.join(), 1)
