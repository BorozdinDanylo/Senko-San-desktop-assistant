# Клієнт поєднує мікрофон, програвач, системний лоток і зв’язок із Core.

from audio import Microphone
from audio.output import Player
from senko_client.ipc import DesktopIPC
from senko_client.tray import DesktopTray


class Client:
    def __init__(self) -> None:
        self.microphone: Microphone = Microphone()
        self.player: Player = Player()

        self.senko: DesktopIPC = DesktopIPC(self.microphone)
        self.tray: DesktopTray = DesktopTray(self.microphone)
        self.tray.item.mode = self.senko.mode
        self.tray.item.update()

    async def start(self) -> None:
        await self.senko.start()
        self.tray.start()

    async def stop(self) -> None:
        await self.tray.stop()
        try:
            await self.microphone.stop_streaming()
        finally:
            try:
                await self.senko.stop()
            finally:
                await self.player.stop()
