# Перевіряємо реакцію програвача й мікрофона на переривання відповіді.

import asyncio
import unittest
from typing import Any
import sounddevice as sd
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np

from audio.input import Microphone, SAMPLE_RATE
from audio.output import Player
from senko_client.components import Events, Queues
from senko_protocol.event import AsyncEvent


class DesktopInterruptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_stops_playback_clears_queue_and_blocks_late_chunks(
        self,
    ) -> None:
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()

        with (
            patch.object(Queues, 'audio_queue', queue),
            patch('audio.output.sd.stop') as stop,
        ):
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

    async def test_interrupt_releases_active_playback_and_plays_next_response(
        self,
    ) -> None:
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        started: asyncio.Event = asyncio.Event()
        stream: MagicMock = MagicMock(closed=False, active=True)

        def play_audio() -> None:
            stream.closed = False
            stream.active = not started.is_set()
            started.set()

        def stop_audio() -> None:
            stream.closed = True
            stream.active = False

        with (
            patch.object(Queues, 'audio_queue', queue),
            patch(
                'audio.output.sf.read',
                return_value=(np.zeros(1), SAMPLE_RATE),
            ),
            patch('audio.output.sd.OutputStream', return_value=stream),
            patch.object(
                stream,
                'start',
                side_effect=play_audio,
            ) as play,
            patch.object(stream, 'abort', side_effect=stop_audio),
            patch.object(
                stream,
                'stop',
                side_effect=stop_audio,
            ),
            patch(
                'audio.output.sd.stop',
                side_effect=stop_audio,
            ),
        ):
            worker: asyncio.Task[None] = asyncio.create_task(
                player.play_audio()
            )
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

    async def test_bad_audio_does_not_kill_playback_worker(self) -> None:
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        stream: MagicMock = MagicMock(closed=False, active=False)

        with (
            patch.object(Queues, 'audio_queue', queue),
            patch(
                'audio.output.sf.read',
                side_effect=[
                    ValueError('bad audio'),
                    (np.zeros(1), SAMPLE_RATE),
                ],
            ),
            patch('audio.output.sd.OutputStream', return_value=stream) as play,
            patch(
                'audio.output.sd.stop',
            ),
            self.assertLogs('audio.output', level='ERROR'),
        ):
            worker: asyncio.Task[None] = asyncio.create_task(
                player.play_audio()
            )
            try:
                player.receive_audio('bad', b'bad')
                player.receive_audio('good', b'good')
                await asyncio.wait_for(queue.join(), 1)
                play.assert_called_once()
                self.assertFalse(worker.done())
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

    async def test_two_seconds_emit_once_per_recording_and_keep_audio(
        self,
    ) -> None:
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

    async def test_short_command_keeps_internal_pause_and_trims_endpoint(
        self,
    ) -> None:
        self.microphone._status = True
        speech: np.ndarray = np.full((1600, 1), 0.2, dtype=np.float32)
        silence: np.ndarray = np.zeros_like(speech)

        with (
            patch("audio.input.MAX_SILENT_LENGTH", 0.6),
            patch.object(
                Events.on_audio_complete,
                "emit",
                new_callable=AsyncMock,
            ) as submit,
        ):
            frame: np.ndarray
            for frame in [
                silence,
                speech,
                speech,
                silence,
                silence,
                speech,
                *([silence] * 5),
            ]:
                self.microphone.sound_buffer_control(frame)

            await self.settle()
            submit.assert_not_awaited()
            self.microphone.sound_buffer_control(silence)
            await self.settle()
            submit.assert_awaited_once()
            recording: np.ndarray = submit.call_args.args[0]
            self.assertEqual(len(recording), 7 * 1600)
            self.assertEqual(np.count_nonzero(recording), 3 * 1600)

            for frame in [speech, *([silence] * 12)]:
                self.microphone.sound_buffer_control(frame)
            await self.settle()
            submit.assert_awaited_once()

    async def test_disabled_microphone_and_silence_do_not_interrupt(
        self,
    ) -> None:
        chunk: np.ndarray = np.full((1600, 1), 0.1, dtype=np.float32)
        for _ in range(30):
            self.microphone.sound_buffer_control(chunk)

        self.assertEqual(self.microphone.sound_buffer, [])
        self.microphone._status = True
        for _ in range(30):
            self.microphone.sound_buffer_control(np.zeros_like(chunk))

        await self.settle()
        self.interrupt.assert_not_awaited()


class VolumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_callback_applies_live_gain_clips_and_pads(self) -> None:
        player: Player = Player.__new__(Player)
        Player.__init__(player)
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        stream: MagicMock = MagicMock(closed=False, active=False)

        with (
            patch.object(Queues, 'audio_queue', queue),
            patch(
                'audio.output.sf.read',
                return_value=(
                    np.array([0.25, -0.25, 0.75], dtype=np.float32),
                    SAMPLE_RATE,
                ),
            ),
            patch(
                'audio.output.sd.OutputStream', return_value=stream
            ) as output,
        ):
            worker: asyncio.Task[None] = asyncio.create_task(
                player.play_audio()
            )
            try:
                player.receive_audio('reply', b'audio')
                await asyncio.wait_for(queue.join(), 1)
                callback: Any = output.call_args.kwargs['callback']
                data: np.ndarray = np.empty((1, 1), dtype=np.float32)
                callback(data, 1, None, None)
                self.assertEqual(data[0, 0], 0.25)
                player.volume = 200
                callback(data, 1, None, None)
                self.assertEqual(data[0, 0], -0.5)
                data = np.empty((2, 1), dtype=np.float32)

                with self.assertRaises(sd.CallbackStop):
                    callback(data, 2, None, None)
                np.testing.assert_array_equal(data[:, 0], [1.0, 0.0])
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
