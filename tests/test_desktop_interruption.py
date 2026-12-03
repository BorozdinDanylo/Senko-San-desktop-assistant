import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import numpy as np

from audio.input import Microphone, SAMPLE_RATE
from audio.output import Player
from senko_client.components import Events, Queues
from senko_protocol.event import AsyncEvent


class DesktopInterruptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_stops_playback_clears_queue_and_blocks_late_chunks(self) -> None:
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        with patch.object(Queues, 'audio_queue', queue), patch('audio.output.sd.stop') as stop:
            player.receive_audio('first', b'playing')
            player.receive_audio('first', b'queued')
            player.response_started('still-generating')
            await player.interrupt()
            stop.assert_called_once()
            self.assertTrue(queue.empty())
            await asyncio.wait_for(queue.join(), 1)
            player.receive_audio('first', b'late')
            player.receive_audio('still-generating', b'late-first-chunk')
            self.assertTrue(queue.empty())
            player.receive_audio('new', b'new-audio')
            self.assertEqual(queue.get_nowait(), ('new', b'new-audio'))

    async def test_interrupt_releases_active_playback_and_plays_next_response(self) -> None:
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        started: asyncio.Event = asyncio.Event()
        release: asyncio.Event = asyncio.Event()

        async def wait_for_audio(*args: object) -> None:
            started.set()
            await release.wait()

        with patch.object(Queues, 'audio_queue', queue), patch(
            'audio.output.sf.read', return_value=(np.zeros(1), SAMPLE_RATE),
        ), patch('audio.output.sd.play') as play, patch(
            'audio.output.asyncio.to_thread', side_effect=wait_for_audio,
        ), patch('audio.output.sd.stop', side_effect=release.set):
            worker: asyncio.Task[None] = asyncio.create_task(player.play_audio())
            try:
                player.receive_audio('old', b'playing')
                await asyncio.wait_for(started.wait(), 1)
                player.receive_audio('old', b'queued')
                await player.interrupt()
                player.receive_audio('old', b'late')
                player.receive_audio('next', b'new')
                await asyncio.wait_for(queue.join(), 1)
                self.assertEqual(play.call_count, 2)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)


class MicrophoneInterruptionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        Microphone.singleton = None
        self.addCleanup(setattr, Microphone, 'singleton', None)
        self.microphone: Microphone = Microphone()
        self.event: AsyncEvent[[]] = AsyncEvent()
        self.interrupt: AsyncMock = AsyncMock()
        self.event.subscribe(self.interrupt)
        self.enterContext(patch.object(Events, 'on_interrupt', self.event))

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)

    async def test_two_seconds_emit_once_per_recording_and_keep_audio(self) -> None:
        self.microphone._status = True
        chunk: np.ndarray = np.full((1600, 1), 0.1, dtype=np.float32)
        for _ in range(19):
            self.microphone.sound_buffer_control(chunk)
        await self.settle()
        self.interrupt.assert_not_awaited()
        self.microphone.sound_buffer_control(chunk)
        await self.settle()
        self.interrupt.assert_awaited_once_with()
        for _ in range(10):
            self.microphone.sound_buffer_control(chunk)
        await self.settle()
        self.interrupt.assert_awaited_once()
        self.assertEqual(self.microphone.recorded_samples, SAMPLE_RATE * 3)
        self.microphone.clear_recording()
        for _ in range(20):
            self.microphone.sound_buffer_control(chunk)
        await self.settle()
        self.assertEqual(self.interrupt.await_count, 2)

    async def test_disabled_microphone_and_silence_do_not_interrupt(self) -> None:
        chunk: np.ndarray = np.full((1600, 1), 0.1, dtype=np.float32)
        for _ in range(30):
            self.microphone.sound_buffer_control(chunk)
        self.assertEqual(self.microphone.sound_buffer, [])
        self.microphone._status = True
        for _ in range(30):
            self.microphone.sound_buffer_control(np.zeros_like(chunk))
        await self.settle()
        self.interrupt.assert_not_awaited()
