"""Native speech libraries and CUDA live exclusively in this disposable process."""
import io
import json
import os
import struct
import sys
from typing import Any


def main() -> None:
    # Importing listener.whisper must remain lightweight for this entry point.
    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio
    import numpy as np

    device: str = os.environ.get("SENKO_WHISPER_DEVICE", "cuda")
    model: Any = WhisperModel(
        os.environ.get("SENKO_WHISPER_MODEL", "large-v3"), device=device,
        compute_type=os.environ.get("SENKO_WHISPER_COMPUTE_TYPE", "int8" if device == "cpu" else "float16"),
        cpu_threads=int(os.environ.get("SENKO_WHISPER_CPU_THREADS", "2")), local_files_only=True,
    )
    line: bytes
    while line := sys.stdin.buffer.readline():
        request: dict[str, Any] = json.loads(line)
        size: int = request["size"]
        if size == 0:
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
            samples: Any = decode_audio(io.BytesIO(audio), sampling_rate=16000) if request["encoded"] else np.frombuffer(audio, dtype="<f4")
            segments: Any
            segments, _ = model.transcribe(samples, language=os.environ.get("SENKO_WHISPER_LANGUAGE", "uk"), vad_filter=True)
            result = {"text": " ".join(segment.text.strip() for segment in segments).strip()}
        except Exception as error:
            result = {"error": type(error).__name__}
        payload: bytes = json.dumps(result, ensure_ascii=False).encode()
        sys.stdout.buffer.write(struct.pack("!I", len(payload)) + payload)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
