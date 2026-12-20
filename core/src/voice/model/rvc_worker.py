# Процес RVC очищує сигнал і перетворює тембр голосу.

"""Private Python 3.12 worker for the B2 voice. stdin/stdout carry framed mono PCM."""

import hashlib
from io import BytesIO
from pathlib import Path
import struct
import sys
from typing import Any, BinaryIO
from zipfile import ZipFile

from rvc_filters import envelope as smooth_envelope

import faiss
import librosa
import numpy as np
from scipy.ndimage import gaussian_filter, gaussian_filter1d, maximum_filter1d
from scipy.signal import butter, istft, resample_poly, sosfiltfilt, stft
import torch
from transformers import HubertModel
from rvc.lib.algorithm.synthesizers import Synthesizer
from rvc.lib.predictors.RMVPE import RMVPE0Predictor

RATE: int = 24000
ARCHIVE: str = (
    "2a17e8ddb16e8b9b2638798fe32a7b48e1e8a734df44d1fda798493cb5dbee71"
)


def level(x: np.ndarray) -> np.ndarray:
    return x * min(
        0.085 / max(float(np.mean(x * x) ** 0.5), 1e-6),
        0.87 / max(float(np.max(abs(x))), 1e-6),
    )


def soften(x: np.ndarray) -> np.ndarray:
    db: np.ndarray = 10 * np.log10(smooth_envelope(x * x, 600) + 1e-10)
    gain: np.ndarray = np.clip((-19 - db) * 0.47, -5, 2) * np.clip(
        (db + 52) / 18, 0, 1
    )
    bright: np.ndarray = sosfiltfilt(
        butter(2, 2600, fs=RATE, btype="high", output="sos"), x
    )
    energy: np.ndarray = 10 * np.log10(
        smooth_envelope(bright * bright, 312) + 1e-10
    )
    harsh: np.ndarray = np.clip((energy + 35) / 15, 0, 1)
    return level((x - bright * (0.10 + 0.28 * harsh)) * 10 ** (gain / 20))


def smooth(x: np.ndarray) -> np.ndarray:
    f: np.ndarray = librosa.pyin(
        x, fmin=160, fmax=780, sr=RATE, frame_length=1024, hop_length=240
    )[0]
    voiced: np.ndarray = np.isfinite(f).astype(float)
    if not voiced.any():
        return x
    notes: np.ndarray = 12 * np.log2(np.nan_to_num(f, nan=400) / 400)
    avg: np.ndarray = gaussian_filter1d(notes * voiced, 10) / (
        gaussian_filter1d(voiced, 10) + 1e-6
    )
    delta: np.ndarray = gaussian_filter1d(
        voiced
        * np.clip(
            (avg - notes) * 0.48 - 0.18 * np.maximum(notes - 2, 0), -1.6, 0.65
        ),
        2,
    )
    delta -= delta.sum() * gaussian_filter1d(voiced, 2) / voiced.sum()

    # Згладжуємо різкі зміни висоти тону зі збереженням тривалості.
    axis: np.ndarray = np.arange(len(x))
    stretch: np.ndarray = 2 ** (
        -np.interp(axis, np.arange(len(f)) * 240, delta) / 12
    )
    clock: np.ndarray = np.cumsum(stretch) - stretch[0]
    clock *= axis[-1] / clock[-1]
    positions: np.ndarray = np.interp(axis, clock, axis)
    up: np.ndarray = resample_poly(x, 8, 1, window=("kaiser", 10))
    return np.interp(positions * 8, np.arange(len(up)), up)


def clean(x: np.ndarray) -> np.ndarray:
    db: np.ndarray = 10 * np.log10(smooth_envelope(x * x, 72) + 1e-12)
    envelope: np.ndarray = maximum_filter1d(db, 337)
    z: np.ndarray = stft(x, RATE, nperseg=768, noverlap=672)[2]
    # Оцінюємо шум за фактичними паузами замість фіксованих часових
    # міток демозапису.
    quiet: np.ndarray = envelope[::96] < -55

    if quiet.sum() >= 5:
        power: np.ndarray = abs(z) ** 2
        noise: np.ndarray = gaussian_filter1d(
            np.median(power[:, : len(quiet)][:, quiet], axis=1), 1.2
        )[:, None]
        gain: np.ndarray = gaussian_filter(
            np.maximum(
                0.4, 1 - 1.6 * noise / (gaussian_filter(power, (1, 1)) + 1e-14)
            ),
            (1.3, 1.8),
        )
        x = istft(z * gain, RATE, nperseg=768, noverlap=672)[1][: len(x)]
    x *= 10 ** (
        -smooth_envelope(np.clip((-envelope - 49) * 1.25, 0, 20), 120) / 20
    )
    x[:480] *= np.linspace(0, 1, 480)
    x[-480:] *= np.linspace(1, 0, 480)
    return x


class Converter:
    def __init__(self) -> None:
        with Path("2.zip").open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != ARCHIVE:
                raise ValueError("Unexpected NeuroSenko weights")
            with ZipFile(file) as archive:
                model: dict[str, Any] = torch.load(
                    BytesIO(archive.read("senkoRvc_v1.pth")),
                    map_location="cpu",
                    weights_only=True,
                )
                self.index: Any = faiss.deserialize_index(
                    np.frombuffer(archive.read("senkoRvc_v1.index"), np.uint8)
                )

        self.index.nprobe = 8
        self.vectors: np.ndarray = self.index.reconstruct_n(
            0, self.index.ntotal
        )
        config: list[Any] = list(model["config"])
        config[-3] = model["weight"]["emb_g.weight"].shape[0]
        self.net: Synthesizer = Synthesizer(
            *config, use_f0=True, text_enc_hidden_dim=768, vocoder="HiFi-GAN"
        )
        del self.net.enc_q
        self.net.load_state_dict(model["weight"])
        self.net.eval().cuda()
        self.pitch: RMVPE0Predictor = RMVPE0Predictor(
            "rmvpe.pt", device="cuda"
        )
        self.encoder: HubertModel = (
            HubertModel.from_pretrained(".", local_files_only=True)
            .eval()
            .cuda()
        )

    def convert(self, pcm: bytes) -> bytes:
        audio: np.ndarray = np.frombuffer(pcm, "<i2").astype("float32") / 32768
        if len(audio) < 1024 or not audio.any():
            return pcm
        x: np.ndarray = librosa.resample(audio, orig_sr=RATE, target_sr=16000)
        x = sosfiltfilt(
            butter(5, 48, btype="highpass", fs=16000, output="sos"), x
        ).astype("float32")
        x = np.pad(x * 0.9 / max(np.max(abs(x)), 1e-5), 16000, mode="reflect")
        h: np.ndarray = (
            self.encoder(torch.from_numpy(x)[None].cuda())
            .last_hidden_state[0]
            .cpu()
            .numpy()
        )
        f: np.ndarray = self.pitch.infer_from_audio(x)[: len(h) * 2]
        scores: np.ndarray
        ids: np.ndarray
        scores, ids = self.index.search(h, 8)
        weights: np.ndarray = np.where(
            ids >= 0, np.maximum(scores, 1e-6) ** -2, 0
        )
        weights /= np.maximum(weights.sum(axis=1, keepdims=True), 1e-20)
        mix: np.ndarray = (self.vectors[ids] * weights[:, :, None]).sum(
            axis=1
        ) * 0.7 + h * 0.3
        protect: np.ndarray = np.where(f[:, None] > 0, 1.0, 0.33)
        emb: np.ndarray = mix.repeat(2, axis=0) * protect + h.repeat(
            2, axis=0
        ) * (1 - protect)
        pitch: np.ndarray = np.rint(
            np.clip(
                1 + 254 * np.log((700 + f) / 750) / np.log(1800 / 750), 1, 255
            )
        )

        torch.manual_seed(42)
        y: np.ndarray = (
            self.net.infer(
                torch.as_tensor(emb[None], device="cuda", dtype=torch.float32),
                torch.tensor([len(f)], device="cuda"),
                torch.as_tensor(pitch[None], device="cuda", dtype=torch.long),
                torch.as_tensor(f[None], device="cuda", dtype=torch.float32),
                torch.tensor([0], device="cuda"),
            )[0][0, 0]
            .cpu()
            .numpy()[48000:-48000]
        )
        if len(y) < 2048 or not np.isfinite(y).all():
            raise ValueError("Invalid RVC output")
        result: np.ndarray = clean(
            smooth(soften(resample_poly(y.astype(float), 1, 2)))
            * 10 ** (1.5 / 20)
        )
        return (
            np.clip(np.rint(result * 32768), -32768, 32767)
            .astype("<i2")
            .tobytes()
        )


def main() -> None:
    output: BinaryIO = sys.stdout.buffer
    sys.stdout = sys.stderr
    torch.set_grad_enabled(False)
    converter: Converter = Converter()
    header: bytes

    while header := sys.stdin.buffer.read(4):
        size: int = struct.unpack("<I", header)[0]
        pcm: bytes = sys.stdin.buffer.read(size)
        if len(pcm) != size:
            return
        result: bytes = converter.convert(pcm)
        output.write(struct.pack("<I", len(result)) + result)
        output.flush()


if __name__ == "__main__":
    main()
