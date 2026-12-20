# Меню лотка пов’язує дії користувача з командами клієнта.

"""D-BusMenu used by StatusNotifier hosts such as Waybar."""

from typing import Any
from collections.abc import Awaitable, Callable
from dbus_fast import PropertyAccess, Variant
from dbus_fast.service import ServiceInterface, dbus_property, method, signal

MENU_PATH: str = "/SenkoMenu"
type Action = Callable[[str, str], Awaitable[None]]
type Properties = dict[str, Variant]


class TrayMenu(ServiceInterface):
    def __init__(self, action: Action) -> None:
        super().__init__("com.canonical.dbusmenu")
        self.action: Action = action
        self.labels: dict[int, str] = {
            0: "",
            1: "Мікрофон",
            2: "Увімкнути",
            3: "Вимкнути",
            4: "Режим роботи",
            5: "Active — розмова",
            6: "Silent — справи",
            7: "Sleep — сон",
        }
        self.children: dict[int, list[int]] = {
            0: [1, 4],
            1: [2, 3],
            4: [5, 6, 7],
        }
        self.actions: dict[int, tuple[str, str]] = {
            2: ("SetMicrophone", "on"),
            3: ("SetMicrophone", "off"),
            5: ("SetMode", "active"),
            6: ("SetMode", "silent"),
            7: ("SetMode", "sleep"),
        }

    def properties(self, item: int, names: list[str]) -> Properties:
        result: Properties = {
            "label": Variant("s", self.labels[item]),
            "enabled": Variant("b", True),
            "visible": Variant("b", True),
        }
        if item in self.children:
            result["children-display"] = Variant("s", "submenu")
        return {
            key: value
            for key, value in result.items()
            if not names or key in names
        }

    def layout(self, item: int, depth: int, names: list[str]) -> list[Any]:
        return [
            item,
            self.properties(item, names),
            [
                Variant("(ia{sv}av)", self.layout(child, depth - 1, names))
                for child in self.children.get(item, [])
                if depth != 0
            ],
        ]

    @method()
    def GetLayout(self, parent: 'i', depth: 'i', names: 'as') -> 'u(ia{sv}av)':
        return [1, self.layout(parent, depth, names)]

    @method()
    def GetGroupProperties(self, ids: 'ai', names: 'as') -> 'a(ia{sv})':
        return [
            [item, self.properties(item, names)]
            for item in ids
            if item in self.labels
        ]

    @method()
    def GetProperty(self, item: 'i', name: 's') -> 'v':
        return self.properties(item, [])[name]

    @method()
    async def Event(
        self, item: 'i', event: 's', data: 'v', timestamp: 'u'
    ) -> '':
        if event == "clicked" and item in self.actions:
            await self.action(*self.actions[item])

    @method()
    async def EventGroup(self, events: 'a(isvu)') -> 'ai':
        errors: list[int] = []
        item: int
        event: str
        data: Variant
        timestamp: int

        for item, event, data, timestamp in events:
            if item not in self.labels:
                errors.append(item)
            elif event == "clicked" and item in self.actions:
                await self.action(*self.actions[item])

        return errors

    @method()
    def AboutToShowGroup(self, ids: 'ai') -> 'aiai':
        return [[], [item for item in ids if item not in self.labels]]

    @method()
    def AboutToShow(self, item: 'i') -> 'b':
        return False

    @dbus_property(access=PropertyAccess.READ)
    def Version(self) -> 'u':
        return 3

    @dbus_property(access=PropertyAccess.READ)
    def TextDirection(self) -> 's':
        return "ltr"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> 's':
        return "normal"

    @dbus_property(access=PropertyAccess.READ)
    def IconThemePath(self) -> 'as':
        return []

    @signal()
    def LayoutUpdated(self, revision: int, parent: int) -> 'ui':
        return [revision, parent]
