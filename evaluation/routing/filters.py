# Порівнюємо реалізації згладжування на однаковому тестовому сигналі.

"""Run in the VoiceStudio RVC Python environment with rvc-five/deps on PYTHONPATH."""

from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from scipy.ndimage import gaussian_filter1d

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "core/src/voice/model")
)
from rvc_filters import envelope


def compare() -> None:
    rng: np.random.Generator = np.random.default_rng(42)
    size: int
    sigma: int
    baseline: float = 0
    optimized: float = 0

    for size in (2048, 24000, 96000):
        values: np.ndarray
        for values in (
            rng.random(size) ** 2,
            np.zeros(size),
            np.eye(1, size)[0],
        ):
            for sigma in (72, 120, 312, 600):
                start: float = perf_counter()
                reference: np.ndarray = gaussian_filter1d(values, sigma)
                baseline += perf_counter() - start
                start = perf_counter()
                actual: np.ndarray = envelope(values, sigma)
                optimized += perf_counter() - start
                np.testing.assert_allclose(
                    actual, reference, rtol=1e-10, atol=1e-13
                )
                assert actual.min() >= 0

    print("36 comparisons, seconds", baseline, optimized)


if __name__ == "__main__":
    compare()
