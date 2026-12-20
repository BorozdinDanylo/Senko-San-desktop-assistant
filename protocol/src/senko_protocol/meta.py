# Метаклас зберігає єдиний екземпляр кожного класу.

from typing import Any
from abc import ABCMeta


class SingletonMeta(ABCMeta):
    _instances: dict[type, Any] = {}

    def __call__(cls, *args, **kwargs):
        if cls not in cls._instances:
            cls._instances[cls] = super().__call__(*args, **kwargs)

        return cls._instances[cls]
