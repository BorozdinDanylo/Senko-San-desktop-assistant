# Core і Desktop використовують однакові значення команд мікрофона й
# режимів.

from enum import Enum, IntEnum


class MicrophoneActions(IntEnum):
    OFF = 1
    ON = 2
    SWITCH = 3


class RuntimeMode(str, Enum):
    ACTIVE = "active"
    SILENT = "silent"
    SLEEP = "sleep"
