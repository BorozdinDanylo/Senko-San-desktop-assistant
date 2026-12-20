# Спільні типи описують масиви аудіоданих на межі клієнта та ядра.

from numpy.typing import NDArray
import numpy as np


type AudioArray = NDArray[np.float32]


__all__ = ["AudioArray"]
