# Перевіряємо команди мікрофона й запис під час утримання кнопки.

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np

from senko_client.components import Events

from audio.input import Microphone
from audio import input as audio_input
from senko_protocol.enum import MicrophoneActions


class MicrophoneCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_microphone_recovers_when_pipewire_becomes_available(
        self,
    ) -> None:
        Microphone.singleton = None
        self.addCleanup(setattr, Microphone, 'singleton', None)
        microphone: Microphone = Microphone()
        self.addAsyncCleanup(microphone.stop_streaming)
        opened: asyncio.Event = asyncio.Event()
        context: MagicMock = MagicMock()
        context.__enter__.side_effect = lambda: opened.set()

        with (
            patch.object(audio_input, 'MICROPHONE_RETRY_DELAY', 0.001),
            patch.object(
                audio_input.sd,
                'InputStream',
                side_effect=[
                    audio_input.sd.PortAudioError('audio session not ready'),
                    context,
                ],
            ) as factory,
            self.assertLogs(audio_input.logger, level='WARNING'),
        ):
            await microphone.start_streaming()
            await asyncio.wait_for(opened.wait(), 1)
            self.assertEqual(factory.call_count, 2)
            self.assertIsNotNone(microphone.stream)
            self.assertFalse(microphone.stream.done())
            await microphone.stop_streaming()

        context.__exit__.assert_called_once()
        self.assertFalse(microphone.status)

    async def test_microphone_off_cancels_retry_without_reopening_device(
        self,
    ) -> None:
        Microphone.singleton = None
        self.addCleanup(setattr, Microphone, 'singleton', None)
        microphone: Microphone = Microphone()
        self.addAsyncCleanup(microphone.stop_streaming)

        with patch.object(
            audio_input.sd,
            'InputStream',
            side_effect=audio_input.sd.PortAudioError('offline'),
        ) as factory:
            with self.assertLogs(audio_input.logger, level='WARNING'):
                await microphone.start_streaming()
                await asyncio.sleep(0)

            await microphone.set_status(MicrophoneActions.OFF)
            await asyncio.sleep(0)

        self.assertEqual(factory.call_count, 1)
        self.assertIsNone(microphone.stream)
        self.assertFalse(microphone.status)

    async def test_on_off_switch_release_stream_and_clear_audio(self) -> None:
        Microphone.singleton = None
        microphone: Microphone = Microphone()
        started: int = 0
        stopped: int = 0

        async def record() -> None:
            nonlocal started, stopped
            started += 1

            try:
                await asyncio.Event().wait()
            finally:
                stopped += 1

        with patch.object(microphone, "create_stream", side_effect=record):
            try:
                await microphone.set_status(MicrophoneActions.ON)
                await asyncio.sleep(0)
                first_stream: asyncio.Task[None] | None = microphone.stream

                await microphone.set_status(MicrophoneActions.ON)
                self.assertIs(microphone.stream, first_stream)
                self.assertTrue(microphone.status)

                await microphone.set_status(MicrophoneActions.SWITCH)
                self.assertFalse(microphone.status)
                self.assertIsNone(microphone.stream)
                self.assertEqual(stopped, 1)

                await microphone.set_status(MicrophoneActions.SWITCH)
                await asyncio.sleep(0)
                self.assertTrue(microphone.status)
                self.assertEqual(started, 2)

                await microphone.set_status(MicrophoneActions.OFF)
                await microphone.set_status(MicrophoneActions.OFF)
                self.assertFalse(microphone.status)
                self.assertEqual(stopped, 2)
                self.assertEqual(microphone.sound_buffer, [])
            finally:
                await microphone.stop_streaming()
                Microphone.singleton = None


class PushToTalkTests(unittest.IsolatedAsyncioTestCase):
    async def test_toggle_preserves_pauses_submits_once_and_restores_state(
        self,
    ) -> None:
        initial: bool
        for initial in (False, True):
            with self.subTest(initial=initial):
                Microphone.singleton = None
                microphone: Microphone = Microphone()

                async def stream() -> None:
                    await asyncio.Event().wait()

                with (
                    patch.object(
                        microphone, "create_stream", side_effect=stream
                    ),
                    patch.object(
                        Events.on_audio_complete,
                        "emit",
                        new_callable=AsyncMock,
                    ) as submit,
                ):
                    try:
                        if initial:
                            await microphone.start_streaming()
                        await microphone.toggle_push_to_talk()
                        self.assertTrue(microphone.status)
                        self.assertTrue(microphone.push_to_talk)
                        audio: np.ndarray = np.ones(
                            (1600, 1), dtype=np.float32
                        )
                        microphone.sound_buffer_control(audio)
                        microphone.start_silent_at = -1000.0
                        chunk_index: int

                        for chunk_index in range(25):
                            microphone.sound_buffer_control(
                                np.zeros_like(audio)
                            )
                        submit.assert_not_awaited()
                        self.assertEqual(len(microphone.sound_buffer), 26)
                        await microphone.toggle_push_to_talk()
                        submit.assert_awaited_once()
                        self.assertEqual(
                            len(submit.call_args.args[0]), 26 * 1600
                        )
                        self.assertEqual(microphone.status, initial)
                        self.assertFalse(microphone.push_to_talk)
                        self.assertEqual(microphone.sound_buffer, [])
                    finally:
                        await microphone.stop_streaming()
                        Microphone.singleton = None

    async def test_microphone_off_finishes_manual_recording_once_and_stays_off(
        self,
    ) -> None:
        initial: bool
        for initial in (False, True):
            with self.subTest(initial=initial):
                Microphone.singleton = None
                microphone: Microphone = Microphone()

                async def stream() -> None:
                    await asyncio.Event().wait()

                with (
                    patch.object(
                        microphone, "create_stream", side_effect=stream
                    ),
                    patch.object(
                        Events.on_audio_complete,
                        "emit",
                        new_callable=AsyncMock,
                    ) as submit,
                ):
                    try:
                        if initial:
                            await microphone.start_streaming()
                        await microphone.toggle_push_to_talk()
                        microphone.sound_buffer_control(
                            np.ones((1600, 1), dtype=np.float32)
                        )
                        await microphone.set_status(MicrophoneActions.OFF)
                        self.assertFalse(microphone.push_to_talk)
                        self.assertFalse(microphone.status)
                        self.assertIsNone(microphone.stream)
                        submit.assert_awaited_once()
                        self.assertEqual(len(submit.call_args.args[0]), 1600)
                        await microphone.set_status(MicrophoneActions.OFF)
                        self.assertFalse(
                            await microphone.finish_push_to_talk(restore=False)
                        )
                        submit.assert_awaited_once()
                    finally:
                        await microphone.stop_streaming()
                        Microphone.singleton = None

    async def test_empty_recording_is_not_submitted(self) -> None:
        Microphone.singleton = None
        self.addCleanup(setattr, Microphone, "singleton", None)
        microphone: Microphone = Microphone()

        with (
            patch.object(microphone, "create_stream", new_callable=AsyncMock),
            patch.object(
                Events.on_audio_complete,
                "emit",
                new_callable=AsyncMock,
            ) as submit,
        ):
            await microphone.toggle_push_to_talk()
            await microphone.toggle_push_to_talk()

        submit.assert_not_awaited()
        self.assertFalse(microphone.status)
