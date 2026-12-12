"""Optional manual recording; audio libraries are loaded only when requested."""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from senko_protocol.typing import AudioArray


def record(duration: float = 5.0) -> AudioArray:
    import sounddevice as sd

    sample_rate: int = 16_000
    audio: AudioArray = sd.rec(int(duration * sample_rate), samplerate=sample_rate, channels=1, dtype="float32")
    sd.wait()
    return audio.flatten()
