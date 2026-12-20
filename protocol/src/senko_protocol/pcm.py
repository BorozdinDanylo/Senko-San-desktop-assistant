# Номер пакета задає порядок усередині потоку PCM однієї фрази.

"""One ordered PCM16 little-endian stream per speech fragment."""

from dataclasses import dataclass

RATE: int = 24000
CHANNELS: int = 1
BLOCK_BYTES: int = 9600


@dataclass(frozen=True)
class Packet:
    response: str
    stream: str
    generation: int
    sequence: int
    action: str
    data: bytes = b""
