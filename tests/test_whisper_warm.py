# Перевіряємо прогрівання Whisper перед звичайним розпізнаванням.

"""Whisper warm-up must leave the real audio protocol and decoder settings intact."""

from collections.abc import Iterator
from io import BytesIO
import json
import os
import struct
import sys
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

import numpy as np

from listener.whisper import process_worker


class WhisperWarmTests(unittest.TestCase):
    def exchange(
        self, device: str, *, warm: bool, fail: bool = False
    ) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []

        def transcribe(
            samples: np.ndarray, **settings: Any
        ) -> tuple[Iterator[Any], None]:
            def decode() -> Iterator[Any]:
                calls.append(settings)
                if settings["vad_filter"]:
                    self.assertEqual(len(samples), 1)
                    yield SimpleNamespace(text=" Привіт ")
                else:
                    self.assertEqual(len(samples), 16000)
                    self.assertFalse(samples.any())
                    if fail:
                        raise RuntimeError("cold kernel unavailable")
                    yield SimpleNamespace(text="discard me")

            return decode(), None

        model: Any = SimpleNamespace(transcribe=transcribe)
        native: Any = SimpleNamespace(
            WhisperModel=lambda *args, **kwargs: model
        )
        audio: Any = SimpleNamespace(decode_audio=None)
        request: bytes = b'{"size":4,"encoded":false}\n' + struct.pack(
            "<f", 0.1
        )
        if warm:
            request = b'{"size":0,"encoded":false}\n' + request
        output: BytesIO = BytesIO()

        with (
            patch.dict(
                sys.modules,
                {"faster_whisper": native, "faster_whisper.audio": audio},
            ),
            patch.dict(
                os.environ,
                SENKO_WHISPER_DEVICE=device,
                SENKO_WHISPER_LANGUAGE="uk",
            ),
            patch.object(
                sys, "stdin", SimpleNamespace(buffer=BytesIO(request))
            ),
            patch.object(sys, "stdout", SimpleNamespace(buffer=output)),
        ):
            process_worker.main()

        output.seek(0)
        expected: str
        for expected in ["", "Привіт"] if warm else ["Привіт"]:
            size: int = struct.unpack("!I", output.read(4))[0]
            self.assertEqual(json.loads(output.read(size)), {"text": expected})

        self.assertEqual(output.read(), b"")
        self.assertEqual(calls[-1], {"language": "uk", "vad_filter": True})
        return calls

    def test_explicit_cuda_warm_runs_bounded_decode_and_discards_dummy_text(
        self,
    ) -> None:
        calls: list[dict[str, Any]] = self.exchange("cuda", warm=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["max_new_tokens"], 1)
        self.assertFalse(calls[0]["vad_filter"])

    def test_warm_failure_does_not_consume_real_request(self) -> None:
        self.assertEqual(len(self.exchange("cuda", warm=True, fail=True)), 2)

    def test_cpu_and_direct_first_utterance_have_no_extra_decode(self) -> None:
        self.assertEqual(len(self.exchange("cpu", warm=True)), 1)
        self.assertEqual(len(self.exchange("cuda", warm=False)), 1)
