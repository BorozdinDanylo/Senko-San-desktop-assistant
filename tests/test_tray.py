"""Exercise the tray wire contract on a real session D-Bus daemon."""

import asyncio
import os
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method

from senko_client.components import Events
from senko_client.tray import DesktopTray, ITEM_PATH, WATCHER, microphone_pixmaps


class Watcher(ServiceInterface):
    def __init__(self) -> None:
        super().__init__(WATCHER)
        self.registered: asyncio.Event = asyncio.Event()
        self.path: str = ""

    @method()
    def RegisterStatusNotifierItem(self, service: 's') -> None:
        self.path = service
        self.registered.set()


class TrayTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration_live_state_and_watcher_restart(self) -> None:
        process: asyncio.subprocess.Process = await asyncio.create_subprocess_exec(
            "dbus-daemon", "--session", "--nofork", "--print-address=1",
            stdout=asyncio.subprocess.PIPE,
        )
        assert process.stdout is not None
        address: str = (await process.stdout.readline()).decode().strip()
        bus: MessageBus = await MessageBus(bus_address=address).connect()
        watcher: Watcher = Watcher()
        bus.export("/StatusNotifierWatcher", watcher)
        await bus.request_name(WATCHER)
        microphone: Any = SimpleNamespace(status=False, active=False)
        tray: DesktopTray = DesktopTray(microphone)
        try:
            with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": address}):
                tray.start()
                await asyncio.wait_for(watcher.registered.wait(), 5)
                self.assertEqual(watcher.path, ITEM_PATH)
                names: Any = bus.get_proxy_object("org.freedesktop.DBus", "/org/freedesktop/DBus", await bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")).get_interface("org.freedesktop.DBus")
                connections: list[str] = await names.call_list_names()
                peer: str = next(name for name in connections if name.startswith(":") and name != bus.unique_name)
                proxy: Any = bus.get_proxy_object(peer, ITEM_PATH, await bus.introspect(peer, ITEM_PATH))
                properties: Any = proxy.get_interface("org.freedesktop.DBus.Properties")
                interface: str = "org.kde.StatusNotifierItem"
                menu_path: str = (await properties.call_get(interface, "Menu")).value
                menu_proxy: Any = bus.get_proxy_object(peer, menu_path, await bus.introspect(peer, menu_path))
                menu: Any = menu_proxy.get_interface("com.canonical.dbusmenu")
                revision: int
                layout: Any
                revision, layout = await menu.call_get_layout(0, -1, [])
                self.assertEqual(revision, 1)
                self.assertEqual(len(layout[2]), 2)
                from dbus_fast import Variant
                with patch.object(tray.menu, "action", new_callable=AsyncMock) as action:
                    await menu.call_event(7, "clicked", Variant("s", ""), 0)
                    action.assert_awaited_once_with("SetMode", "sleep")
                    errors: list[int] = await menu.call_event_group([[6, "clicked", Variant("s", ""), 0], [99, "clicked", Variant("s", ""), 0]])
                    self.assertEqual(errors, [99])
                    action.assert_awaited_with("SetMode", "silent")
                    self.assertEqual(await menu.call_about_to_show_group([1, 4, 99]), [[], [99]])
                off: Any = await properties.call_get(interface, "IconPixmap")
                self.assertEqual((await properties.call_get(interface, "ToolTip")).value[3], "Microphone off")
                changed: asyncio.Event = asyncio.Event()
                proxy.get_interface(interface).on_new_icon(changed.set)
                microphone.status = True
                microphone.active = True
                await Events.on_microphone_changed.emit(True)
                await asyncio.wait_for(changed.wait(), 2)
                on: Any = await properties.call_get(interface, "IconPixmap")
                self.assertNotEqual(off.value, on.value)
                self.assertEqual((await properties.call_get(interface, "ToolTip")).value[3], "Microphone on")
                microphone.active = False
                await Events.on_microphone_changed.emit(True)
                self.assertIn("waiting", (await properties.call_get(interface, "ToolTip")).value[3])
                await bus.release_name(WATCHER)
                await asyncio.sleep(3.2)
                watcher.registered.clear()
                await bus.request_name(WATCHER)
                await asyncio.wait_for(watcher.registered.wait(), 5)
        finally:
            await tray.stop()
            bus.disconnect()
            await bus.wait_for_disconnect()
            process.terminate()
            await process.wait()

    def test_icon_pixel_format_and_distinct_states(self) -> None:
        states: list[Any] = [microphone_pixmaps(False, False), microphone_pixmaps(True, False), microphone_pixmaps(True, True)]
        self.assertNotEqual(states[0], states[1])
        self.assertNotEqual(states[1], states[2])
        state: Any
        for state in states:
            width: int
            height: int
            pixels: bytes
            for width, height, pixels in state:
                self.assertEqual(len(pixels), width * height * 4)
                self.assertIn(255, pixels[::4])
                self.assertIn(0, pixels[::4])
