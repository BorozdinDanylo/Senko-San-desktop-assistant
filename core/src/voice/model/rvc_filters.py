# Згладжена огинаюча характеризує зміну рівня сигналу в часі.

"""Large one-dimensional Gaussian filters for the isolated RVC worker."""

from functools import lru_cache

import numpy as np
from scipy.signal import fftconvolve
from scipy.signal.windows import gaussian


@lru_cache(maxsize=4)
def kernel(sigma: int) -> np.ndarray:
    weights: np.ndarray = gaussian(8 * sigma + 1, sigma)
    return weights / weights.sum()


def envelope(values: np.ndarray, sigma: int) -> np.ndarray:
    """Match ndimage's half-sample reflection and default four-sigma truncation."""
    padded: np.ndarray = np.pad(values, 4 * sigma, mode="symmetric")
    # Потужність і величина ослаблення в дБ тут невід’ємні. Біля тиші
    # похибка округлення може дати від’ємний аргумент логарифма.
    return np.maximum(fftconvolve(padded, kernel(sigma), mode="valid"), 0)
