# Дочірній процес завантажує Whisper і приймає послідовні запити на
# розпізнавання.

"""Native speech libraries and CUDA live exclusively in this disposable process."""

import io
import json
import os
import struct
import sys
from typing import Any


def main() -> None:
    # Для цього запуску імпорт listener.whisper має залишатися легким.
    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio
    import numpy as np

    device: str = os.environ.get("SENKO_WHISPER_DEVICE", "cuda")
    model: Any = WhisperModel(
        os.environ.get("SENKO_WHISPER_MODEL", "large-v3"),
        device=device,
        compute_type=os.environ.get(
            "SENKO_WHISPER_COMPUTE_TYPE",
            "int8" if device == "cpu" else "float16",
        ),
        cpu_threads=int(os.environ.get("SENKO_WHISPER_CPU_THREADS", "2")),
        local_files_only=True,
    )
    language: str = os.environ.get("SENKO_WHISPER_LANGUAGE", "uk")
    segments: Any
    line: bytes

    while line := sys.stdin.buffer.readline():
        request: dict[str, Any] = json.loads(line)
        size: int = request["size"]
        if size == 0:
            # Завантаження ваг ще не прогріває ядра CUDA й декодер.
            # Витрачаємо на це час лише за явним фоновим запитом.
            if device == "cuda":
                try:
                    segments, _ = model.transcribe(
                        np.zeros(16000, dtype=np.float32),
                        language=language,
                        vad_filter=False,
                        temperature=0.0,
                        beam_size=1,
                        max_new_tokens=1,
                        without_timestamps=True,
                    )
                    tuple(segments)
                except ValueError, RuntimeError:
                    # Збій необов’язкового прогрівання не повинен
                    # блокувати звичайний запит.
                    pass
            ready: bytes = b'{"text":""}'
            sys.stdout.buffer.write(struct.pack("!I", len(ready)) + ready)
            sys.stdout.buffer.flush()
            continue
        if not 0 < size <= 25 * 1024 * 1024:
            raise ValueError("Invalid speech input size")
        audio: bytes = sys.stdin.buffer.read(size)
        if len(audio) != size:
            return
        result: dict[str, str]

        try:
            samples: Any = (
                decode_audio(io.BytesIO(audio), sampling_rate=16000)
                if request["encoded"]
                else np.frombuffer(audio, dtype="<f4")
            )
            segments, _ = model.transcribe(
                samples, language=language, vad_filter=True
            )
            result = {
                "text": " ".join(
                    segment.text.strip() for segment in segments
                ).strip()
            }
        except Exception as error:
            result = {"error": type(error).__name__}

        payload: bytes = json.dumps(result, ensure_ascii=False).encode()
        sys.stdout.buffer.write(struct.pack("!I", len(payload)) + payload)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
