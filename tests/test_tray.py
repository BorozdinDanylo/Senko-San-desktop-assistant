# Перевіряємо оновлення стану лотка та повторну реєстрацію після
# перезапуску.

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
from senko_client.tray import (
    DesktopTray,
    ITEM_PATH,
    WATCHER,
    microphone_pixmaps,
)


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
        process: asyncio.subprocess.Process = (
            await asyncio.create_subprocess_exec(
                "dbus-daemon",
                "--session",
                "--nofork",
                "--print-address=1",
                stdout=asyncio.subprocess.PIPE,
            )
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
                names: Any = bus.get_proxy_object(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    await bus.introspect(
                        "org.freedesktop.DBus", "/org/freedesktop/DBus"
                    ),
                ).get_interface("org.freedesktop.DBus")
                connections: list[str] = await names.call_list_names()
                peer: str = next(
                    name
                    for name in connections
                    if name.startswith(":") and name != bus.unique_name
                )
                proxy: Any = bus.get_proxy_object(
                    peer, ITEM_PATH, await bus.introspect(peer, ITEM_PATH)
                )
                properties: Any = proxy.get_interface(
                    "org.freedesktop.DBus.Properties"
                )
                interface: str = "org.kde.StatusNotifierItem"
                menu_path: str = (
                    await properties.call_get(interface, "Menu")
                ).value
                menu_proxy: Any = bus.get_proxy_object(
                    peer, menu_path, await bus.introspect(peer, menu_path)
                )
                menu: Any = menu_proxy.get_interface("com.canonical.dbusmenu")
                revision: int
                layout: Any
                revision, layout = await menu.call_get_layout(0, -1, [])
                self.assertEqual(revision, 1)
                self.assertEqual(len(layout[2]), 2)
                from dbus_fast import Variant

                with patch.object(
                    tray.menu, "action", new_callable=AsyncMock
                ) as action:
                    await menu.call_event(7, "clicked", Variant("s", ""), 0)
                    action.assert_awaited_once_with("SetMode", "sleep")
                    errors: list[int] = await menu.call_event_group(
                        [
                            [6, "clicked", Variant("s", ""), 0],
                            [99, "clicked", Variant("s", ""), 0],
                        ]
                    )
                    self.assertEqual(errors, [99])
                    action.assert_awaited_with("SetMode", "silent")
                    self.assertEqual(
                        await menu.call_about_to_show_group([1, 4, 99]),
                        [[], [99]],
                    )

                await proxy.get_interface(interface).call_scroll(
                    -120, "vertical"
                )
                self.assertEqual(tray.item.player.volume, 95)
                self.assertIn(
                    "95%",
                    (await properties.call_get(interface, "ToolTip")).value[3],
                )
                tray.item.player.volume = 100
                assert tray.item.volume_timer is not None
                tray.item.volume_timer.cancel()
                tray.item.hide_volume()
                off: Any = await properties.call_get(interface, "IconPixmap")
                self.assertEqual(
                    (await properties.call_get(interface, "ToolTip")).value[3],
                    "Microphone off",
                )
                changed: asyncio.Event = asyncio.Event()
                proxy.get_interface(interface).on_new_icon(changed.set)
                microphone.status = True
                microphone.active = True

                await Events.on_microphone_changed.emit(True)
                await asyncio.wait_for(changed.wait(), 2)
                on: Any = await properties.call_get(interface, "IconPixmap")
                self.assertNotEqual(off.value, on.value)
                self.assertEqual(
                    (await properties.call_get(interface, "ToolTip")).value[3],
                    "Microphone on",
                )
                microphone.active = False

                await Events.on_microphone_changed.emit(True)
                self.assertIn(
                    "waiting",
                    (await properties.call_get(interface, "ToolTip")).value[3],
                )
                from senko_protocol.enum import RuntimeMode

                await Events.on_mode_changed.emit(RuntimeMode.SILENT)
                await Events.on_work_status.emit(
                    "tool:terminal_execute", "T-123: Verify tray"
                )
                tooltip: str = (
                    await properties.call_get(interface, "ToolTip")
                ).value[3]
                self.assertIn("Executing tool: terminal_execute", tooltip)
                self.assertIn("Goal: T-123: Verify tray", tooltip)
                await Events.on_work_status.emit(
                    "generating", "T-123: Verify tray"
                )
                self.assertIn(
                    "Generating text",
                    (await properties.call_get(interface, "ToolTip")).value[3],
                )
                await Events.on_mode_changed.emit(RuntimeMode.SLEEP)
                self.assertIn(
                    "Sleep",
                    (await properties.call_get(interface, "ToolTip")).value[3],
                )
                self.assertNotIn(
                    "Goal:",
                    (await properties.call_get(interface, "ToolTip")).value[3],
                )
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
        from senko_client.tray import voice_pixmaps

        states: list[Any] = [
            microphone_pixmaps(False, False),
            microphone_pixmaps(True, False),
            microphone_pixmaps(True, True),
            voice_pixmaps("processing"),
            voice_pixmaps("synthesizing"),
            voice_pixmaps("playing"),
            voice_pixmaps("idle", 200),
        ]
        self.assertEqual(len({state[0][2] for state in states}), len(states))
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


class VoiceTrayTests(unittest.IsolatedAsyncioTestCase):
    async def test_phases_timings_interrupt_and_volume_overlay(self) -> None:
        from senko_client.tray import voice_pixmaps
        from senko_protocol.enum import RuntimeMode

        tray: DesktopTray = DesktopTray(
            SimpleNamespace(status=True, active=True)
        )

        with patch(
            'senko_client.tray.monotonic', side_effect=[10.0, 12.0, 15.0, 16.0]
        ):
            await tray.voice_phase('', 'processing')
            self.assertEqual(tray.item.pixmaps, voice_pixmaps('processing'))
            await tray.voice_phase('reply', 'synthesizing')
            self.assertIn('2.00s', tray.item.description)
            await tray.voice_phase('reply', 'playing')
            self.assertIn('3.00s', tray.item.description)
            # Викликаємо реалізацію експортованого методу D-Bus напряму.
            tray.item.Scroll.__wrapped__(tray.item, -120, 'vertical')
            self.assertEqual(tray.item.player.volume, 95)
            self.assertEqual(tray.item.pixmaps, voice_pixmaps('playing', 95))
            await tray.interrupted()
            await asyncio.sleep(1.05)
            self.assertEqual(tray.item.pixmaps, microphone_pixmaps(True, True))

        await tray.mode_changed(RuntimeMode.SLEEP)
        self.assertIn('Sleep', tray.item.description)

    async def test_transcription_timing(self) -> None:
        from senko_client.tray import voice_pixmaps

        tray: DesktopTray = DesktopTray(
            SimpleNamespace(status=True, active=True)
        )

        with patch(
            "senko_client.tray.monotonic",
            side_effect=[10.0, 11.0, 11.25, 13.0, 14.0, 15.0],
        ):
            await tray.voice_phase("", "processing")
            await tray.voice_phase("", "transcribing")
            self.assertEqual(tray.item.pixmaps, voice_pixmaps("transcribing"))
            await tray.voice_phase("", "transcribed")
            self.assertEqual(tray.item.pixmaps, voice_pixmaps("processing"))
            await tray.voice_phase("reply", "synthesizing")
            self.assertIn("3.00s", tray.item.description)
            await tray.interrupted()
            self.assertIn("STT: 0.25s", tray.item.description)
            await tray.voice_phase("", "processing")
            self.assertNotIn("STT:", tray.item.description)

    async def test_volume_bounds_and_horizontal_scroll(self) -> None:
        from senko_client.tray import TrayItem

        item: TrayItem = TrayItem(SimpleNamespace(status=False, active=False))
        item.player.volume = 100
        item.Scroll.__wrapped__(item, 120, 'horizontal')
        self.assertEqual(item.player.volume, 100)
        delta: int

        for delta in [120] * 30 + [-120] * 50:
            item.Scroll.__wrapped__(item, delta, 'vertical')
            self.assertGreaterEqual(item.player.volume, 0)
            self.assertLessEqual(item.player.volume, 200)

        self.assertEqual(item.player.volume, 0)
        assert item.volume_timer is not None
        item.volume_timer.cancel()
        item.player.volume = 100
