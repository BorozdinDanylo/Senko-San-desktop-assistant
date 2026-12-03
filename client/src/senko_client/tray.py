"""Waybar-compatible StatusNotifierItem on the desktop session bus."""

import asyncio
import logging
from typing import Any

from dbus_fast import BusType, PropertyAccess
from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError, InvalidAddressError
from dbus_fast.service import ServiceInterface, dbus_property, method, signal

from audio import Microphone
from senko_protocol.enum import RuntimeMode
from senko_client.components import Events
from senko_client.tray_menu import TrayMenu, MENU_PATH


logger: logging.Logger = logging.getLogger(__name__)
ITEM_PATH: str = "/StatusNotifierItem"
WATCHER: str = "org.kde.StatusNotifierWatcher"
type Pixmaps = list[list[Any]]


def microphone_pixmaps(enabled: bool, active: bool) -> Pixmaps:
    """Draw original microphone glyphs as network-order ARGB, without themes."""
    result: Pixmaps = []
    size: int
    for size in (22, 32, 48):
        pixels: bytearray = bytearray()
        color: tuple[int, int, int] = (94, 210, 130) if active else (245, 190, 65) if enabled else (240, 100, 105)
        y: int
        x: int
        for y in range(size):
            for x in range(size):
                px: float = (x + 0.5) * 32 / size
                py: float = (y + 0.5) * 32 / size
                capsule: bool = (12 <= px <= 20 and 7 <= py <= 17) or (px - 16) ** 2 + (py - 7) ** 2 <= 16 or (px - 16) ** 2 + (py - 17) ** 2 <= 16
                arc: bool = 8 <= px <= 24 and 13 <= py <= 18 and (px <= 10 or px >= 22)
                bowl: bool = py >= 18 and 36 <= (px - 16) ** 2 + (py - 18) ** 2 <= 64
                stand: bool = (15 <= px <= 17 and 25 <= py <= 29) or (11 <= px <= 21 and 28 <= py <= 30)
                slash: bool = not enabled and 4 <= px <= 28 and abs(py - (32 - px)) <= 1.5
                pixels.extend((255, *color) if capsule or arc or bowl or stand or slash else (0, 0, 0, 0))
        result.append([size, size, bytes(pixels)])
    return result


def mode_pixmaps(mode: RuntimeMode) -> Pixmaps:
    result: Pixmaps = []
    size: int
    for size in (22, 32, 48):
        pixels: bytearray = bytearray()
        x: int
        y: int
        for y in range(size):
            for x in range(size):
                px: float = (x + .5) * 32 / size
                py: float = (y + .5) * 32 / size
                if mode == RuntimeMode.SLEEP:
                    filled: bool = (px - 16) ** 2 + (py - 16) ** 2 <= 144 and (px - 22) ** 2 + (py - 11) ** 2 > 121
                    color: tuple[int, int, int] = (160, 170, 245)
                else:
                    filled = (7 <= px <= 25 and (6 <= py <= 8 or 24 <= py <= 26)) or (7 <= px <= 9 and 6 <= py <= 26) or (23 <= px <= 25 and 6 <= py <= 26) or (11 <= px <= 15 and abs(py - px - 4) <= 1.5) or (15 <= px <= 22 and abs(py - (34 - px)) <= 1.5)
                    color = (90, 195, 220)
                pixels.extend((255, *color) if filled else (0, 0, 0, 0))
        result.append([size, size, bytes(pixels)])
    return result


class TrayItem(ServiceInterface):
    def __init__(self, microphone: Microphone) -> None:
        super().__init__("org.kde.StatusNotifierItem")
        self.microphone: Microphone = microphone
        self.mode: RuntimeMode = RuntimeMode.ACTIVE
        self.pixmaps: Pixmaps = []
        self.description: str = ""
        self.update()

    def update(self) -> None:
        self.pixmaps = microphone_pixmaps(self.microphone.status, self.microphone.active)
        self.description = "Microphone on" if self.microphone.active else "Microphone enabled; waiting for audio device" if self.microphone.status else "Microphone off"
        if self.mode != RuntimeMode.ACTIVE:
            self.pixmaps = mode_pixmaps(self.mode)
            self.description = "Sleep — waiting for a mode command" if self.mode == RuntimeMode.SLEEP else "Silent — working on todo.md"
        self.emit_properties_changed({"IconPixmap": self.pixmaps, "ToolTip": self.ToolTip})
        self.NewIcon()
        self.NewToolTip()

    @dbus_property(access=PropertyAccess.READ)
    def Category(self) -> 's':
        return "ApplicationStatus"

    @dbus_property(access=PropertyAccess.READ)
    def Id(self) -> 's':
        return "senko"

    @dbus_property(access=PropertyAccess.READ)
    def Title(self) -> 's':
        return "Senko"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> 's':
        return "Active"

    @dbus_property(access=PropertyAccess.READ)
    def WindowId(self) -> 'u':
        return 0

    @dbus_property(access=PropertyAccess.READ)
    def IconName(self) -> 's':
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def IconPixmap(self) -> 'a(iiay)':
        return self.pixmaps

    @dbus_property(access=PropertyAccess.READ)
    def ToolTip(self) -> '(sa(iiay)ss)':
        return ["", self.pixmaps, "Senko", self.description]

    @dbus_property(access=PropertyAccess.READ)
    def ItemIsMenu(self) -> 'b':
        return False

    @dbus_property(access=PropertyAccess.READ)
    def Menu(self) -> 'o':
        return MENU_PATH

    @method()
    def Activate(self, x: 'i', y: 'i') -> None:
        pass

    @method()
    def SecondaryActivate(self, x: 'i', y: 'i') -> None:
        pass

    @method()
    def ContextMenu(self, x: 'i', y: 'i') -> None:
        pass

    @method()
    def Scroll(self, delta: 'i', orientation: 's') -> None:
        pass

    @signal()
    def NewIcon(self) -> None:
        pass

    @signal()
    def NewToolTip(self) -> None:
        pass


class DesktopTray:
    """Optional UI: reconnect independently without interrupting audio or IPC."""

    def __init__(self, microphone: Microphone) -> None:
        self.item: TrayItem = TrayItem(microphone)
        self.menu: TrayMenu = TrayMenu(self.control)
        self.worker: asyncio.Task[None] | None = None

    async def control(self, member: str, value: str) -> None:
        from senko_client.senko_cli import invoke
        try:
            await invoke(member, value)
        except (OSError, EOFError, RuntimeError, DBusError, TimeoutError) as error:
            logger.warning("Cannot apply tray action: %s", error)

    async def mode_changed(self, mode: RuntimeMode) -> None:
        self.item.mode = mode
        self.item.update()

    async def changed(self, enabled: bool) -> None:
        self.item.update()

    def start(self) -> None:
        if self.worker is None:
            Events.on_mode_changed.subscribe(self.mode_changed)
            Events.on_microphone_changed.subscribe(self.changed)
            self.item.update()
            self.worker = asyncio.create_task(self.run())

    async def run(self) -> None:
        while True:
            bus: MessageBus | None = None
            try:
                bus = MessageBus(bus_type=BusType.SESSION)
                await bus.connect()
                bus.export(ITEM_PATH, self.item)
                bus.export(MENU_PATH, self.menu)
                owner: str | None = None
                while bus.connected:
                    try:
                        async with asyncio.timeout(3):
                            node: Any = await bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")
                            daemon: Any = bus.get_proxy_object("org.freedesktop.DBus", "/org/freedesktop/DBus", node).get_interface("org.freedesktop.DBus")
                            current: str = await daemon.call_get_name_owner(WATCHER)
                            if current != owner:
                                node = await bus.introspect(WATCHER, "/StatusNotifierWatcher")
                                watcher: Any = bus.get_proxy_object(WATCHER, "/StatusNotifierWatcher", node).get_interface(WATCHER)
                                await watcher.call_register_status_notifier_item(ITEM_PATH)
                                owner = current
                    except (DBusError, TimeoutError):
                        owner = None
                    await asyncio.sleep(3)
            except (OSError, EOFError, DBusError, InvalidAddressError, TimeoutError) as error:
                logger.info("Senko tray unavailable: %s", error)
            finally:
                if bus is not None:
                    bus.unexport(MENU_PATH)
                    bus.unexport(ITEM_PATH)
                    bus.disconnect()
                    if bus.unique_name is not None:
                        try:
                            await bus.wait_for_disconnect()
                        except (OSError, EOFError):
                            pass
            await asyncio.sleep(3)

    async def stop(self) -> None:
        if self.worker is not None:
            Events.on_mode_changed.unsubscribe(self.mode_changed)
            Events.on_microphone_changed.unsubscribe(self.changed)
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None
